# Payout file late

Raised 2026-12-17T08:10:00Z by the on-call desk. `ship_payouts` did not produce its file.

## Run history

| job | status | started | ended | error |
|---|---|---|---|---|
| ship_payouts | success | 2026-12-16T08:00:00Z | 2026-12-16T08:03:00Z | |
| ship_payouts | failed | 2026-12-17T08:00:00Z | 2026-12-17T08:02:00Z | ConnectionError: could not resolve host sftp-old.paybridge.example |

## Configuration changes

| time | component | setting | old value | new value |
|---|---|---|---|---|
| 2026-12-16T17:20:00Z | ship_payouts | sftp_host | sftp.paybridge.example | sftp-old.paybridge.example |

## Notes

The marketing newsletter also went out late yesterday.
