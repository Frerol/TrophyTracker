"""Argument template parsing and complete emulator command lines."""
import re
from pathlib import Path

from ..domain import EmulatorConfig
from ..errors import LaunchError

_PLACEHOLDER = "{rom_path}"
_FLATPAK_ID = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2,}")


def _emulator_arguments(config: EmulatorConfig, rom_path: Path) -> list[str]:
    core = config.core
    if core is not None and str(core).strip() not in ("", "."):
        return ["-L", str(core), str(rom_path)]
    if config.arguments is None:
        return [str(rom_path)]
    tokens = _parse_template(config.arguments)
    replaced: list[str] = []
    used = False
    rom_text = str(rom_path)
    for token in tokens:
        if _PLACEHOLDER in token:
            used = True
            token = token.replace(_PLACEHOLDER, rom_text)
        replaced.append(token)
    if not used:
        replaced.append(rom_text)
    return replaced


def _parse_template(template: str) -> list[str]:
    tokens: list[str] = []
    buffer: list[str] = []
    quote: str | None = None
    started = False
    for character in template:
        if quote is not None:
            if character == quote:
                quote = None
                started = True
            else:
                buffer.append(character)
        elif character in ("'", '"'):
            quote = character
            started = True
        elif character.isspace():
            if started:
                tokens.append("".join(buffer))
                buffer = []
                started = False
        else:
            buffer.append(character)
            started = True
    if quote is not None:
        raise LaunchError("The emulator argument template has an unmatched quote.")
    if started:
        tokens.append("".join(buffer))
    return tokens


def _installation_arguments(installation: str | None) -> list[str]:
    value = (installation or "").strip()
    if not value:
        return []
    folded = value.casefold()
    if folded == "user":
        return ["--user"]
    if folded == "system":
        return ["--system"]
    return [f"--installation={value}"]


def launch_arguments(config: EmulatorConfig, rom_path: Path) -> tuple[str, ...]:
    """Return the complete emulator argv, including the executable."""
    executable = str(config.executable)
    if executable.strip() in ("", "."):
        raise LaunchError("The emulator executable is not configured.")
    arguments = _emulator_arguments(config, rom_path)
    if config.flatpak_id:
        if not _FLATPAK_ID.fullmatch(config.flatpak_id):
            raise LaunchError("The Flatpak application ID is invalid.")
        argv = [executable, "run"]
        argv.extend(_installation_arguments(config.installation))
        argv.append(config.flatpak_id)
        argv.extend(arguments)
    else:
        argv = [executable, *arguments]
    return tuple(argv)
