"""pygira - Gira provisioning CLI."""

import click
from pydantic import ValidationError

from pygira import __version__, command_support
from pygira.commands import bootstrap, config, device, firmware, gds, gpa, maintenance
from pygira.core.types import DeviceType
from pygira.exceptions import PygiraError


def _format_validation_error(exc: ValidationError) -> str:
    """Render validation failures without echoing credential-bearing input values."""
    details = []
    try:
        errors = exc.errors(include_input=False, include_url=False)
    except TypeError:
        # Pydantic 2.0 does not expose these output-filtering arguments. We
        # still render only the location and message fields below, never the
        # credential-bearing input retained in the remaining error mapping.
        errors = exc.errors()
    for error in errors:
        location = ".".join(str(part) for part in error["loc"]) or "configuration"
        details.append(f"{location}: {error['msg']}")
    return "Validation failed:\n" + "\n".join(details)


class PygiraGroup(click.Group):
    """Translate expected library failures once at the CLI boundary."""

    def invoke(self, ctx: click.Context) -> object:
        """Invoke a command and render expected library failures for CLI users."""
        try:
            return super().invoke(ctx)
        except ValidationError as exc:
            raise click.ClickException(_format_validation_error(exc)) from exc
        except (PygiraError, OSError) as exc:
            raise click.ClickException(str(exc)) from exc


@click.group(cls=PygiraGroup)
@click.version_option(version=__version__, prog_name="pygira")
@click.option(
    "--device",
    type=click.Choice(["g1", "x1", "tks-ip"]),
    default=None,
    help="Expected device type",
)
@click.option("--name", "device_name", default=None, help="Named device from devices.toml")
@click.option("--location", default=None, help="Optional location name from devices.toml")
@click.option(
    "--config",
    "config_path",
    default="devices.toml",
    show_default=True,
    help="Path to devices.toml",
)
@click.pass_context
def main(
    ctx: click.Context,
    device: str | None,
    device_name: str | None,
    location: str | None,
    config_path: str,
) -> None:
    """Provision and manage Gira devices."""
    ctx.ensure_object(dict)
    ctx.obj["requested_device"] = DeviceType(device) if device else None
    ctx.obj["device_name"] = device_name
    ctx.obj["location"] = location
    ctx.obj["config_path"] = config_path


config.register(main)
device.register(main)
gds.register(main)
maintenance.register(main)
firmware.register(main)
bootstrap.register(main)
gpa.register(main)
command_support.register(main)
command_support.organize_commands(main)
command_support.annotate_help(main)

if __name__ == "__main__":
    main()
