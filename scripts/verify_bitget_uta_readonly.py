"""Verify a Bitget UTA API key without displaying or storing account balances."""

from __future__ import annotations

import getpass
import os
import sys

from atlas_quant.execution.bitget_readonly import (
    BitgetReadOnlyError,
    BitgetUTAReadOnlyClient,
)


def _credential(environment_name: str, prompt: str) -> str:
    value = os.environ.get(environment_name, "")
    if value.strip():
        return value.strip()
    if not sys.stdin.isatty():
        raise RuntimeError(
            f"{environment_name} is missing; supply it through a local secret manager "
            "or run this command in an interactive terminal"
        )
    value = getpass.getpass(prompt)
    if not value.strip():
        raise RuntimeError(f"{environment_name} must not be empty")
    return value.strip()


def main() -> int:
    try:
        client = BitgetUTAReadOnlyClient(
            _credential("BITGET_API_KEY", "Bitget API key: "),
            _credential("BITGET_API_SECRET", "Bitget API secret: "),
            _credential("BITGET_API_PASSPHRASE", "Bitget API passphrase: "),
        )
        permission_report = client.verify_read_only_permissions()
        settings = client.fetch_account_settings()
        assets = client.fetch_account_assets()
    except (BitgetReadOnlyError, RuntimeError, ValueError) as exc:
        print(f"Bitget UTA read-only verification failed: {exc}", file=sys.stderr)
        return 1

    settings_data = settings.get("data")
    assets_data = assets.get("data")
    if not isinstance(settings_data, dict) or not isinstance(assets_data, dict):
        print("Bitget returned an unexpected account data structure.", file=sys.stderr)
        return 1
    asset_rows = assets_data.get("assets")
    account_mode = settings_data.get("accountMode")
    if not isinstance(asset_rows, list) or not isinstance(account_mode, str):
        print("Bitget returned incomplete UTA account data.", file=sys.stderr)
        return 1

    print("Bitget UTA read-only verification passed.")
    print(f"Account mode: {account_mode}")
    print(f"API key permission: {permission_report['permType']}")
    print("Enabled API scope: UTA management read only")
    print("Trading permission: not granted")
    print("Withdrawal permission: not granted")
    print("IP whitelist: configured (addresses withheld)")
    print(f"UTA asset records retrieved: {len(asset_rows)} (balances withheld)")
    print("No orders, transfers, deposits or withdrawals were submitted.")
    print(
        "Important: UTA asset records are account-wide. They are not a "
        "spot-only spendable-balance ledger."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
