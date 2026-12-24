# FilaMan Label Printer

Preview and print a single label from FilaMan on a **DYMO LabelWriter 550 Turbo or Brother QL-720NW**. You can print a sample or use an existing spool and one of your saved FilaMan presets. The FilaMan server sends the job directly to the printer over RAW TCP.

**Hardware validation is still pending.** Both drivers have been tested with simulated printer responses. A successful transfer does not confirm that a label came out. Check the physical result before printing again.

## Requirements

- A POSIX host such as the FilaMan Linux container. Spool previews require the FilaMan SVG label renderer. Samples work without it.
- A printer reachable from the FilaMan server at a private IPv4 address. DYMO requires two-way RAW communication. Brother supports separate SNMP status checks. Use a trusted local network.
- The `admin:plugins_manage` permission. Spool labels also require `spools:read`.

The integration test uses FilaMan 3.14.2 on macOS. The plugin calls the FilaMan renderer directly, so check the spool preview after upgrading FilaMan.

## Install

1. Download the plugin ZIP from a release or the `label-printer-build` GitHub Actions artifact. For Actions, extract the outer archive once. Keep the inner `label-printer-<version>.zip` intact.
2. Upload the plugin ZIP in FilaMan’s plugin manager and activate **Label Printer**.
3. Open **Label Printer** in the navigation menu or visit `/plugin-page/label-printer`.

## Print your first label

1. Select the DYMO LabelWriter 550 Turbo or Brother QL-720NW. Enter the printer’s IP address and RAW port. The default is `9100`. Check the port against your existing printer queue.
2. Select the roll that matches the package number and save the settings. Verify the DYMO roll number manually. For Brother, select a status method and verify the roll type and length manually. The printer cuts each label automatically.

| Roll | Width × length |
| --- | --- |
| 99010 | 28 × 89 mm |
| 99012 | 36 × 89 mm |
| 99014 | 54 × 101 mm |
| Brother DK-11201 | 29 × 90 mm |
| Brother DK-11208 | 38 × 90 mm |
| Brother DK-11202 | 62 × 100 mm |
| Brother DK-22205 | 62 mm continuous, fixed 100 mm cut |

3. Select **Check status**. This does not feed a label. If the check times out, verify the IP address, port, firewall rules and support for two-way communication.
4. Review the **Sample** preview and select **Print 1 label**. Check the roll, printer and address in the confirmation panel, then select **Confirm print** once. Cancel or press Escape to return without sending a job. Check alignment, margins and paper feed. The QR code should read `FilaMan TEST`.
5. Select **Spool**, enter an existing spool ID, choose a preset and select **Load preview**. The design scales proportionally to fit the printable area. For a larger QR code, use a preset that matches the roll’s aspect ratio. After printing, scan the label and verify the spool ID.

Printing uses the values currently shown in the form. Saved settings are shared by authorized users in `plugin_state/label_printer.json` under FilaMan’s data directory. If the label changes after previewing, reload the preview before printing.

Each confirmation sends one job. There is no automatic printing on spool creation, background queue or automatic retry. If the connection drops during printing, check the printer before trying again. When reporting an issue, include the roll number, firmware version, status and print head codes. Remove private QR data from any photos.

## DYMO LabelWriter 550 Turbo

Use the built-in Ethernet interface and a bidirectional RAW port. **Check status** sends ESC A with no lock. Printing requests a lock and requires a complete 32-byte status reply. If the printer reports wake-up state 4 without a job or error ID, the plugin waits three seconds and repeats the request once. It never resends label data or forces another job to end.

Check the physical roll. Only exact matches to the three supported SKU numbers are used for mismatch detection. Other SKU formats require manual verification. The status panel shows the remaining label count when available. The final status is a snapshot, not proof of paper output. Check the printer before retrying an uncertain job.

## Brother QL-720NW status methods

**Upgrading from 0.2.x** keeps your previous status method. For Brother printers that accept TCP connections but return zero bytes, select **SNMP status (UDP 161)**, save and select **Check status**. New Brother selections default to SNMP.

### SNMP status

The FilaMan server sends a read-only SNMPv1 GET using community `public` to UDP 161. Check reachability from the container itself. The check reads the device model, printer state, error flags, media name and lifetime counter. A status check alone does not open a print connection.

Before sending one RAW TCP job, the plugin requires the expected model, an idle state, clear error flags and matching width. A reported length must match too. A media name like `62mm / 2.4"` cannot distinguish DK-11202 from DK-22205. Always check the roll manually. After sending, the plugin checks for counter changes for up to ten seconds. An increase may reflect another job. Inspect the physical label before retrying.

### RAW with status reply

This legacy method expects bidirectional 32-byte status packets over the RAW connection.

### RAW without status check

If TCP connects but the initial status request consistently receives zero bytes, select **RAW without status check**. This option is off by default. It skips model, media and readiness checks and does not wait for print confirmation. **Test TCP connection** only opens and closes the socket.

Verify the printer address, model and physical roll before confirming one sample. Check the result at the printer before trying again. A successful send only means the data was handed to the socket. There is no automatic fallback or retry. Select a different status method to restore status checks.

## Connection diagnostics

Select **Check status** on the FilaMan installation that will send the print job. Expand **Connection diagnostics** to see the target, elapsed time per step, received byte count and any socket error. The panel opens automatically on connection failures. The plugin keeps diagnostics in the current response only. Remove the printer address before sharing screenshots publicly.

- **TCP connection** (4 seconds). The server could not reach the selected service. Verify the printer address, RAW port and routing from the FilaMan server or container. A connection from a laptop may follow a different route.
- **Wait for printer status** (5 seconds). The connection opened but the server did not receive a complete 32-byte packet. Check whether the RAW service supports two-way communication.
- **Check printer response**. Check the model, roll and reported error flags.
- **Wait for print confirmation** (20 seconds for Brother, 5 for DYMO). The label may already have printed. Inspect the printer before retrying.

## Languages

Label Printer uses your FilaMan profile language. It reads FilaMan’s cached language while the profile loads or if the profile is unavailable. Unsupported languages fall back to English. After changing your language in FilaMan, reopen the plugin to apply it.

The English and German dictionaries live in `label_printer/page.html`. Use the English keys as the reference when adding translations. The API returns stable error codes and English messages. The interface translates the codes, including media states and printer errors. FilaMan supplies preset names and label content.

## Development

Use Python 3.11 in a virtual environment.

```sh
python -m pip install '.[test]'
python -m unittest discover -s tests -v
python scripts/build_release.py
```

Run `node tests/plugin-frame.cjs` with Chrome and `playwright-core` installed to exercise confirmation, cancellation and simulated printing inside the FilaMan iframe sandbox.

The optional integration check requires an adjacent FilaMan checkout with its backend dependencies, Node.js and built SVG label renderer. It uses in-memory SQLite and sends no jobs to a printer.

```sh
PYTHONPATH=../filaman-system/backend python scripts/check_filaman.py dist/label-printer-0.3.2.zip
```

GitHub Actions runs tests on pull requests and pushes to `main`, builds the ZIP twice, compares both files and verifies the SHA-256 checksum. To publish a release, match the versions in `plugin.json` and `pyproject.toml`, then push a new tag such as `label-printer-v0.3.2`. The release job publishes the tested ZIP and checksum.

## References

- [Brother QL-720NW Raster Command Reference](https://download.brother.com/welcome/docp000698/cv_ql600710720_eng_raster_102.pdf)
- [FilaMan label API](https://github.com/Fire-Devils/filaman-system/blob/main/docs/label-api.md)
- [DYMO LabelWriter 550 Series Technical Reference](https://download.dymo.com/dymo/user-guides/LabelWriter/LW550Series/LW%20550%20Technical%20Reference.pdf)
- [DYMO Linux driver](https://github.com/dymosoftware/Drivers/tree/main/LW5xx_Linux/src/lw)

Independent project licensed under the [MIT License](LICENSE).
