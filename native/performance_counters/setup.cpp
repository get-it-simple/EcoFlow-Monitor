#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <aclapi.h>
#include <sddl.h>
#include <shlobj.h>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

namespace {
constexpr wchar_t directory_name[] = L"EcoFlowMonitor-PerfLib-v2";
constexpr wchar_t legacy_directory_name[] = L"EcoFlowMonitor-PerfLib-v1";
constexpr wchar_t manifest_name[] = L"EcoFlowMonitor.man";
constexpr wchar_t library_name[] = L"EcoFlowMonitorCounters.dll";
constexpr wchar_t directory_sddl[] =
    L"O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;AU)";
constexpr wchar_t providers_key[] = L"SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Perflib\\_V2Providers\\";

struct ProviderRegistration {
    PCWSTR provider_guid;
    PCWSTR counter_set_guid;
};

constexpr ProviderRegistration current_provider{
    L"{332c2f71-b46a-4d6d-9e0f-e7db50cb3b8e}", L"{6be3e328-d724-48d6-afc1-dc9ffc35703b}"};
constexpr ProviderRegistration legacy_provider{
    L"{6cbcf307-edef-41aa-9bbb-dfc2cb84ec63}", L"{32982bb9-26d2-4817-b43a-222f8f844f4f}"};

enum class Registration { absent, incomplete, registered, unknown };

enum class SetupResult {
    registered = 0,
    invalid_invocation = 10,
    directory_failed = 11,
    lock_failed = 12,
    resource_failed = 13,
    lodctr_failed = 14,
    registration_failed = 15,
    unlodctr_failed = 16,
    recovery_failed = 17,
    unregistered = 0,
};

struct CloseHandleOnExit {
    void operator()(HANDLE handle) const { CloseHandle(handle); }
};
struct LocalFreeOnExit {
    void operator()(void* memory) const { LocalFree(memory); }
};
struct TaskFreeOnExit {
    void operator()(wchar_t* memory) const { CoTaskMemFree(memory); }
};
struct CloseKeyOnExit {
    void operator()(HKEY key) const { RegCloseKey(key); }
};
using Handle = std::unique_ptr<void, CloseHandleOnExit>;
using LocalMemory = std::unique_ptr<void, LocalFreeOnExit>;

Handle open_directory(const std::wstring& path) {
    HANDLE handle = CreateFileW(path.c_str(), FILE_READ_ATTRIBUTES | READ_CONTROL,
                                FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING,
                                FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    if (handle == INVALID_HANDLE_VALUE) {
        return {};
    }
    Handle directory(handle);
    FILE_ATTRIBUTE_TAG_INFO attributes{};
    if (!GetFileInformationByHandleEx(handle, FileAttributeTagInfo, &attributes, sizeof(attributes)) ||
        (attributes.FileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)) !=
            FILE_ATTRIBUTE_DIRECTORY) {
        return {};
    }
    return directory;
}

bool same_access_entries(PACL actual, PACL expected) {
    if (actual->AceCount != expected->AceCount) {
        return false;
    }
    for (DWORD i = 0; i < expected->AceCount; ++i) {
        void* expected_entry = nullptr;
        if (!GetAce(expected, i, &expected_entry)) {
            return false;
        }
        const auto* expected_header = static_cast<ACE_HEADER*>(expected_entry);
        bool matched = false;
        for (DWORD j = 0; j < actual->AceCount && !matched; ++j) {
            void* actual_entry = nullptr;
            if (!GetAce(actual, j, &actual_entry)) {
                return false;
            }
            const auto* actual_header = static_cast<ACE_HEADER*>(actual_entry);
            matched = actual_header->AceSize == expected_header->AceSize &&
                      std::memcmp(actual_entry, expected_entry, expected_header->AceSize) == 0;
        }
        if (!matched) {
            return false;
        }
    }
    return true;
}

bool has_setup_permissions(HANDLE directory, PSECURITY_DESCRIPTOR expected) {
    PSID owner = nullptr, expected_owner = nullptr;
    PACL dacl = nullptr, expected_dacl = nullptr;
    PSECURITY_DESCRIPTOR actual = nullptr;
    BOOL present = FALSE, defaulted = FALSE;
    SECURITY_DESCRIPTOR_CONTROL control = 0;
    DWORD revision = 0;
    DWORD status = GetSecurityInfo(directory, SE_FILE_OBJECT,
                                   OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
                                   &owner, nullptr, &dacl, nullptr, &actual);
    LocalMemory security(actual);
    return status == ERROR_SUCCESS && owner && dacl &&
           GetSecurityDescriptorControl(actual, &control, &revision) && (control & SE_DACL_PROTECTED) &&
           GetSecurityDescriptorOwner(expected, &expected_owner, &defaulted) && EqualSid(owner, expected_owner) &&
           GetSecurityDescriptorDacl(expected, &present, &expected_dacl, &defaulted) &&
           present && expected_dacl && same_access_entries(dacl, expected_dacl);
}

Handle open_setup_directory(const std::wstring& path, bool create) {
    PSECURITY_DESCRIPTOR descriptor = nullptr;
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(directory_sddl, SDDL_REVISION_1,
                                                               &descriptor, nullptr)) {
        return {};
    }
    LocalMemory security(descriptor);
    SECURITY_ATTRIBUTES attributes{sizeof(attributes), descriptor, FALSE};
    if (create && !CreateDirectoryW(path.c_str(), &attributes) && GetLastError() != ERROR_ALREADY_EXISTS) {
        return {};
    }
    Handle directory = open_directory(path);
    if (!directory || !has_setup_permissions(directory.get(), descriptor)) {
        return {};
    }
    return directory;
}

Handle acquire_setup_lock(const std::wstring& directory) {
    const std::wstring path = directory + L"\\setup.lock";
    HANDLE lock = CreateFileW(path.c_str(), GENERIC_WRITE | DELETE, 0, nullptr, CREATE_NEW,
                              FILE_FLAG_DELETE_ON_CLOSE, nullptr);
    return lock == INVALID_HANDLE_VALUE ? Handle{} : Handle(lock);
}

Handle open_legacy_resource(const std::wstring& path) {
    HANDLE handle = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr,
                                OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    if (handle == INVALID_HANDLE_VALUE) {
        return {};
    }
    Handle resource(handle);
    FILE_ATTRIBUTE_TAG_INFO attributes{};
    if (!GetFileInformationByHandleEx(handle, FileAttributeTagInfo, &attributes, sizeof(attributes)) ||
        (attributes.FileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT))) {
        return {};
    }
    return resource;
}

bool resource_already_written(const std::wstring& path, const void* contents, DWORD size) {
    HANDLE existing = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
                                  nullptr, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    if (existing == INVALID_HANDLE_VALUE) {
        return false;
    }
    Handle file(existing);
    LARGE_INTEGER file_size{};
    if (!GetFileSizeEx(file.get(), &file_size) || file_size.QuadPart != size) {
        return false;
    }
    std::vector<BYTE> bytes(size);
    DWORD read = 0;
    return ReadFile(file.get(), bytes.data(), size, &read, nullptr) && read == size &&
           std::memcmp(bytes.data(), contents, size) == 0;
}

bool write_resource(PCWSTR resource_id, const std::wstring& path) {
    HRSRC resource = FindResourceW(nullptr, resource_id, RT_RCDATA);
    if (!resource) {
        return false;
    }
    HGLOBAL loaded = LoadResource(nullptr, resource);
    const void* contents = loaded ? LockResource(loaded) : nullptr;
    DWORD size = SizeofResource(nullptr, resource);
    if (!contents || size == 0) {
        return false;
    }
    if (resource_already_written(path, contents, size)) {
        return true;
    }
    std::wstring pending = path + L".pending";
    if (!DeleteFileW(pending.c_str()) && GetLastError() != ERROR_FILE_NOT_FOUND) {
        return false;
    }
    Handle file(CreateFileW(pending.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW,
                            FILE_ATTRIBUTE_NORMAL, nullptr));
    if (file.get() == INVALID_HANDLE_VALUE) {
        file.release();
        return false;
    }
    DWORD written = 0;
    bool saved = WriteFile(file.get(), contents, size, &written, nullptr) && written == size &&
                 FlushFileBuffers(file.get());
    file.reset();
    if (saved && MoveFileExW(pending.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
        return true;
    }
    DeleteFileW(pending.c_str());
    return false;
}

Registration registration(const ProviderRegistration& provider, const std::wstring& library) {
    const std::wstring path = std::wstring(providers_key) + provider.provider_guid;
    HKEY key = nullptr;
    LONG status = RegOpenKeyExW(HKEY_LOCAL_MACHINE, path.c_str(), 0, KEY_READ | KEY_WOW64_64KEY, &key);
    if (status != ERROR_SUCCESS) {
        return status == ERROR_FILE_NOT_FOUND ? Registration::absent : Registration::unknown;
    }
    std::unique_ptr<HKEY__, CloseKeyOnExit> provider_key(key);
    std::wstring registered_library(library.size() + 1, L'\0');
    DWORD size = static_cast<DWORD>(registered_library.size() * sizeof(wchar_t));
    DWORD flags = RRF_RT_REG_SZ | RRF_RT_REG_EXPAND_SZ | RRF_NOEXPAND;
    if (RegGetValueW(provider_key.get(), nullptr, L"ApplicationIdentity", flags,
                     nullptr, registered_library.data(), &size) != ERROR_SUCCESS ||
        size != registered_library.size() * sizeof(wchar_t) ||
        CompareStringOrdinal(library.c_str(), -1, registered_library.c_str(), -1, TRUE) != CSTR_EQUAL) {
        return Registration::unknown;
    }
    key = nullptr;
    status = RegOpenKeyExW(provider_key.get(), provider.counter_set_guid, 0, KEY_READ | KEY_WOW64_64KEY, &key);
    if (status != ERROR_SUCCESS) {
        return status == ERROR_FILE_NOT_FOUND ? Registration::incomplete : Registration::unknown;
    }
    RegCloseKey(key);
    return Registration::registered;
}

bool run_counter_tool(PCWSTR tool, const std::wstring& argument, const std::wstring& directory) {
    wchar_t system[MAX_PATH], windows[MAX_PATH];
    UINT system_size = GetSystemDirectoryW(system, ARRAYSIZE(system));
    UINT windows_size = GetWindowsDirectoryW(windows, ARRAYSIZE(windows));
    if (!system_size || system_size >= ARRAYSIZE(system) || !windows_size || windows_size >= ARRAYSIZE(windows)) {
        return false;
    }
    std::wstring executable = std::wstring(system) + L"\\" + tool;
    std::wstring command = L"\"" + executable + L"\" " + argument;
    std::wstring environment = std::wstring(L"SystemRoot=") + windows + L'\0' + L"windir=" + windows + L'\0';
    STARTUPINFOW startup{sizeof(startup)};
    PROCESS_INFORMATION process{};
    if (!CreateProcessW(executable.c_str(), command.data(), nullptr, nullptr, FALSE,
                        CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT, environment.data(), directory.c_str(),
                        &startup, &process)) {
        return false;
    }
    Handle thread(process.hThread);
    Handle child(process.hProcess);
    DWORD exit_code = 0;
    return WaitForSingleObject(child.get(), INFINITE) == WAIT_OBJECT_0 &&
           GetExitCodeProcess(child.get(), &exit_code) && exit_code == 0;
}

bool install_counters(const std::wstring& manifest, const std::wstring& directory) {
    return run_counter_tool(L"lodctr.exe", L"/M:\"" + manifest + L"\"", directory);
}

bool remove_counters(const ProviderRegistration& provider, const std::wstring& library,
                     const std::wstring& directory) {
    run_counter_tool(L"unlodctr.exe", std::wstring(L"/G:") + provider.provider_guid, directory);
    return registration(provider, library) == Registration::absent;
}

enum class DirectoryLockResult { locked, absent, directory_failed, lock_failed };

DirectoryLockResult lock_setup_directory(const std::wstring& directory, bool create,
                                         Handle& setup_directory, Handle& setup_lock) {
    if (!create && GetFileAttributesW(directory.c_str()) == INVALID_FILE_ATTRIBUTES) {
        DWORD error = GetLastError();
        if (error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND) {
            return DirectoryLockResult::absent;
        }
        return DirectoryLockResult::directory_failed;
    }
    setup_directory = open_setup_directory(directory, create);
    if (!setup_directory) {
        return DirectoryLockResult::directory_failed;
    }
    setup_lock = acquire_setup_lock(directory);
    return setup_lock ? DirectoryLockResult::locked : DirectoryLockResult::lock_failed;
}

SetupResult setup() {
    PWSTR path = nullptr;
    if (FAILED(SHGetKnownFolderPath(FOLDERID_ProgramFilesX64, KF_FLAG_DEFAULT_PATH, nullptr, &path))) {
        return SetupResult::directory_failed;
    }
    std::unique_ptr<wchar_t, TaskFreeOnExit> program_files_path(path);
    Handle program_files = open_directory(program_files_path.get());
    if (!program_files) {
        return SetupResult::directory_failed;
    }
    const std::wstring parent(program_files_path.get());
    const std::wstring directory = parent + L"\\" + directory_name;
    Handle setup_directory = open_setup_directory(directory, true);
    if (!setup_directory) {
        return SetupResult::directory_failed;
    }
    Handle exclusive_setup = acquire_setup_lock(directory);
    if (!exclusive_setup) {
        return SetupResult::lock_failed;
    }
    const std::wstring library = directory + L"\\" + library_name;
    const std::wstring manifest = directory + L"\\" + manifest_name;
    if (!write_resource(MAKEINTRESOURCEW(302), library) || !write_resource(MAKEINTRESOURCEW(301), manifest)) {
        return SetupResult::resource_failed;
    }

    const std::wstring legacy_directory = parent + L"\\" + legacy_directory_name;
    const std::wstring legacy_library = legacy_directory + L"\\" + library_name;
    const std::wstring legacy_manifest = legacy_directory + L"\\" + manifest_name;
    Handle prior_directory;
    Handle prior_lock;
    DirectoryLockResult prior_result = lock_setup_directory(
        legacy_directory, false, prior_directory, prior_lock);
    if (prior_result == DirectoryLockResult::directory_failed) {
        return SetupResult::directory_failed;
    }
    if (prior_result == DirectoryLockResult::lock_failed) {
        return SetupResult::lock_failed;
    }

    Registration current = registration(current_provider, library);
    const Registration legacy = registration(legacy_provider, legacy_library);
    if (current == Registration::unknown || legacy == Registration::unknown ||
        (legacy != Registration::absent && !prior_lock)) {
        return SetupResult::registration_failed;
    }
    if (current == Registration::incomplete && !remove_counters(current_provider, library, directory)) {
        return SetupResult::unlodctr_failed;
    }

    Handle prior_manifest_file;
    Handle prior_library_file;
    const bool restore_legacy = legacy == Registration::registered && current != Registration::registered;
    if (restore_legacy) {
        prior_manifest_file = open_legacy_resource(legacy_manifest);
        prior_library_file = open_legacy_resource(legacy_library);
        if (!prior_manifest_file || !prior_library_file) {
            return SetupResult::resource_failed;
        }
    }
    if (legacy != Registration::absent && !remove_counters(legacy_provider, legacy_library, legacy_directory)) {
        return SetupResult::unlodctr_failed;
    }
    if (current == Registration::registered) {
        return SetupResult::registered;
    }

    const bool installed = install_counters(manifest, directory);
    current = registration(current_provider, library);
    if (installed && current == Registration::registered) {
        return SetupResult::registered;
    }
    if (restore_legacy) {
        if (current == Registration::unknown || (current != Registration::absent &&
            !remove_counters(current_provider, library, directory))) {
            return SetupResult::recovery_failed;
        }
        if (!install_counters(legacy_manifest, legacy_directory) ||
            registration(legacy_provider, legacy_library) != Registration::registered) {
            return SetupResult::recovery_failed;
        }
    }
    return installed ? SetupResult::registration_failed : SetupResult::lodctr_failed;
}

SetupResult unregister_counters() {
    PWSTR path = nullptr;
    if (FAILED(SHGetKnownFolderPath(FOLDERID_ProgramFilesX64, KF_FLAG_DEFAULT_PATH, nullptr, &path))) {
        return SetupResult::directory_failed;
    }
    std::unique_ptr<wchar_t, TaskFreeOnExit> program_files_path(path);
    Handle program_files = open_directory(program_files_path.get());
    if (!program_files) {
        return SetupResult::directory_failed;
    }
    const std::wstring parent(program_files_path.get());
    const std::wstring directory = parent + L"\\" + directory_name;
    const std::wstring legacy_directory = parent + L"\\" + legacy_directory_name;
    const std::wstring library = directory + L"\\" + library_name;
    const std::wstring legacy_library = legacy_directory + L"\\" + library_name;

    Registration current = registration(current_provider, library);
    Registration legacy = registration(legacy_provider, legacy_library);
    if (current == Registration::unknown || legacy == Registration::unknown) {
        return SetupResult::registration_failed;
    }
    if (current == Registration::absent && legacy == Registration::absent) {
        return SetupResult::unregistered;
    }

    Handle current_directory = open_setup_directory(directory, true);
    if (!current_directory) {
        return SetupResult::directory_failed;
    }
    Handle current_lock = acquire_setup_lock(directory);
    if (!current_lock) {
        return SetupResult::lock_failed;
    }
    Handle prior_directory;
    Handle prior_lock;
    DirectoryLockResult prior_result = lock_setup_directory(
        legacy_directory, legacy != Registration::absent, prior_directory, prior_lock);
    if (prior_result == DirectoryLockResult::directory_failed) {
        return SetupResult::directory_failed;
    }
    if (prior_result == DirectoryLockResult::lock_failed) {
        return SetupResult::lock_failed;
    }

    current = registration(current_provider, library);
    legacy = registration(legacy_provider, legacy_library);
    if (current == Registration::unknown || legacy == Registration::unknown) {
        return SetupResult::registration_failed;
    }
    if (legacy != Registration::absent && !prior_lock) {
        return SetupResult::directory_failed;
    }
    if (current != Registration::absent && !remove_counters(current_provider, library, directory)) {
        return SetupResult::unlodctr_failed;
    }
    if (legacy != Registration::absent && !remove_counters(legacy_provider, legacy_library, legacy_directory)) {
        return SetupResult::unlodctr_failed;
    }
    return registration(current_provider, library) == Registration::absent &&
                   registration(legacy_provider, legacy_library) == Registration::absent
               ? SetupResult::unregistered
               : SetupResult::unlodctr_failed;
}
}

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR arguments, int) {
    if (!SetDllDirectoryW(L"") || !SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32)) {
        return static_cast<int>(SetupResult::invalid_invocation);
    }
    if (*arguments == L'\0') {
        return static_cast<int>(setup());
    }
    if (wcscmp(arguments, L"--unregister") == 0) {
        return static_cast<int>(unregister_counters());
    }
    return static_cast<int>(SetupResult::invalid_invocation);
}
