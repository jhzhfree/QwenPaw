# -*- coding: utf-8 -*-
"""Operator commands for the QwenPaw Hub enterprise profile."""

import json
from pathlib import Path

import click

from ..hub.bootstrap import get_hub_root
from ..hub.maintenance import (
    MaintenanceError,
    backup_control,
    check_deployment,
    restore_control,
    verify_control,
)

_DIRECTORY = click.Path(path_type=Path, file_okay=False)
_EXISTING_DIRECTORY = click.Path(path_type=Path, file_okay=False, exists=True)


@click.group("hub-maintenance")
def hub_maintenance() -> None:
    """Check deployment and recover the Hub control database."""


@hub_maintenance.command("check")
@click.option("--config", type=click.Path(path_type=Path, dir_okay=False))
@click.option(
    "--probe-directory",
    is_flag=True,
    help="Bind to AD with the configured session reader.",
)
@click.option(
    "--probe-oidc",
    is_flag=True,
    help="Check the configured OIDC signing keys over HTTPS.",
)
@click.pass_context
def check_cmd(
    context: click.Context,
    config: Path | None,
    probe_directory: bool,
    probe_oidc: bool,
) -> None:
    """Report enterprise configuration and optional directory connectivity."""
    result = check_deployment(
        get_hub_root(),
        config,
        probe_directory=probe_directory,
        probe_oidc=probe_oidc,
    )
    click.echo(json.dumps(result, indent=2))
    if not result["configuration_ready"]:
        context.exit(1)


@hub_maintenance.command("backup")
@click.argument("destination", type=_DIRECTORY)
def backup_cmd(destination: Path) -> None:
    """Create a verified control database and vault snapshot."""
    try:
        backup_control(get_hub_root(), destination)
    except MaintenanceError as error:
        raise click.ClickException(str(error)) from error
    click.echo("Hub control snapshot saved and verified.")


@hub_maintenance.command("verify")
@click.argument("snapshot", type=_EXISTING_DIRECTORY)
def verify_cmd(snapshot: Path) -> None:
    """Verify snapshot checksums, database integrity and vault pairing."""
    try:
        verify_control(snapshot)
    except MaintenanceError as error:
        raise click.ClickException(str(error)) from error
    click.echo("Hub control snapshot verified.")


@hub_maintenance.command("restore")
@click.argument("snapshot", type=_EXISTING_DIRECTORY)
@click.argument("new_root", type=_DIRECTORY)
def restore_cmd(snapshot: Path, new_root: Path) -> None:
    """Recover the control plane into a new Hub data directory."""
    try:
        restore_control(snapshot, new_root)
    except MaintenanceError as error:
        raise click.ClickException(str(error)) from error
    click.echo(
        "Hub control plane restored. Personal runtimes await administrator start.",
    )
