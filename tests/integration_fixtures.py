from dataclasses import replace
from pathlib import Path

from ecoflow_monitor.integrations import CliCommand, IntegrationDefinition, IntegrationProfile, Reaction
from ecoflow_monitor.settings import AppSettings, SettingsStore


def demo_integration() -> IntegrationDefinition:
    profiles = tuple(
        IntegrationProfile(f"profile_{index}", f"Profile {index}",
                           activation=Reaction(True, (f"{{app}} {{cli:profile_{index}}}",)))
        for index in range(1, 6)
    )
    mapping = tuple(CliCommand(profile.id, profile.label, ("--profile", str(index)))
                    for index, profile in enumerate(profiles, 1))
    return IntegrationDefinition("demo", "Demo integration", profiles=profiles, mapping=mapping)


def demo_settings(path: Path) -> Path:
    SettingsStore(path).save(replace(AppSettings(), integrations=(demo_integration(),)))
    return path
