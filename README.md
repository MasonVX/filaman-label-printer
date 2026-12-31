# FilaMan Label Printer

Preview and print one label from FilaMan using a **generic IPP printer** or a dedicated RAW TCP driver for the **DYMO LabelWriter 450 Turbo with DYMO Print Server**, **DYMO LabelWriter 550 Turbo** or **Brother QL-720NW**. Choose a sample or an existing spool and a saved FilaMan preset.

## Hardware and connection support

| Connection | Validation |
| --- | --- |
| DYMO LabelWriter 450 Turbo via external DYMO Print Server (RAW TCP + SNMP) | Physical output confirmed with roll 11354 on the 0.9.3 test build, including correct orientation. The print server does not confirm physical completion. |
| Generic IPP/IPPS | A physical generic IPP laser print was reported successful. Development testing also included a virtual CUPS IPP printer. Other printers depend on their advertised formats and media. |
| DYMO LabelWriter 550 Turbo (bidirectional RAW) | Driver implemented. Physical output has not been confirmed. |
| Brother QL-720NW (RAW, optionally SNMP status) | Driver implemented. Physical output has not been confirmed. |

Check the physical roll, orientation, margins and QR readability with one sample before printing more. A successful data transfer alone does not establish that a label came out.

## Requirements

- A POSIX host such as the FilaMan Linux container. Spool previews require the FilaMan SVG label renderer. Samples work without it.
- A printer reachable from the FilaMan server at a private IPv4 address. The 450 Turbo requires SNMP on the external print server. The 550 Turbo requires two-way RAW communication. Brother supports separate SNMP status checks. Use a trusted local network.
- Plugin administration requires `admin:plugins_manage`. Admin spool previews and printing also require `spools:read`. The client printing API requires a separate grant for each identity.

**Minimum supported FilaMan version: 3.14.0.** Local integration checks cover the 3.14.0, 3.14.2 and 3.16.1 backends with the shared SVG renderer on macOS. The plugin calls the FilaMan renderer directly, so check the spool preview after upgrading FilaMan.

## Install

1. Download the [installable ZIP from the latest release](https://github.com/MasonVX/filaman-label-printer/releases/latest) or the `label-printer-build` GitHub Actions artifact. For Actions, extract the outer archive once. Keep the inner `label-printer-<version>.zip` intact.
2. Upload the plugin ZIP in FilaMan’s plugin manager and activate **Label Printer**.
3. Open **Label Printer** in the navigation menu or visit `/plugin-page/label-printer`.
4. In **Settings**, select the connection type, enter the printer address and port, select the physical roll or media, and save. Check status and print one sample before using Quick print or client access.

### Upgrade

Download the new release ZIP and use the plugin manager to install the updated version. Keep the existing plugin state on persistent storage. After upgrading, review the saved printer and roll settings, client grants and spool preview, then print one sample. If moving the installation, preserve both the settings file and the client-access database described below.

In **Settings**, enter an optional printer name (up to 80 characters). Quick print, the print confirmation and client capabilities use this name. Leave it empty to use the reported model, then the IPP printer name, then the driver name. Both IPP attributes remain visible in the status diagnostics. The detected name appears as a placeholder. Apply a discovered printer or check its status and save to make the name available to device clients without a live lookup.

When no client grants exist, a notice below the page title links to **Client printing access**. Direct printing in the plugin remains available to authorized administrators.

## Saving printer settings

**Apply** in the search dialog fills the form. A fixed bar stays visible while printer settings differ from the last saved configuration. Choose **Save** to use the new settings for Quick print and clients, or **Discard** to restore the previous settings, including certificate trust. A status check or test print does not save changes.

When switching to Quick print or following a regular FilaMan link, choose **Save**, **Discard** or **Cancel**. Failed saves keep you on the form. Reloading or closing the tab may show a browser warning. Browser history and navigation controlled by the host application can bypass this prompt. Client grants are managed separately.

## Find a printer via IPP

Open **Settings → Find printers**. New configurations default to **Generic (IPP/IPPS)** on port 631. Both dedicated DYMO drivers hide IPP discovery. Enter the DYMO address manually or switch to **Generic (IPP/IPPS)** to search for another printer. When the browser URL contains a private IPv4 address, the dialog suggests addresses 1 to 254 in the same /24. Check the range before starting. This is a suggestion based on the URL, not a detected network mask. For hostnames and public URLs both fields start empty.

**Start search** runs Bonjour discovery for IPP and IPPS on the FilaMan server. If both range fields are filled, the server also requests IPP printer attributes from `ipp://<address>:631/ipp/print` at up to 256 private IPv4 addresses. This works without multicast if the container can reach the printers directly. Leave both fields empty for Bonjour alone. Results appear in batches. Stopping or closing the dialog prevents further batches. Up to 16 pending queries may finish.

Select a result to inspect its model, state, resolutions, media and document formats. Some devices omit attributes. If a device is missing, expand **Enter an address manually** and try a private IPv4 address, a resolvable hostname or a full URI such as `ipps://label.local:631/ipp/print`. If the printer returns HTTP 426, discovery and manual inspection try IPPS on the same host, port and path. If inspection fails, check the resolved request URI, elapsed time and any HTTP or IPP status code shown in the dialog.

**Apply** fills the form without saving. The dedicated Brother and DYMO 550 Turbo drivers take priority for recognized models and use RAW port 9100. After explicit certificate approval, the plugin keeps IPPS and requires a compatible generic format. Other printers advertising PWG Raster, PDF or Apple Raster (URF) are candidates for the generic driver. The plugin manager installs `zeroconf` for discovery.

## Self-signed IPPS certificates

A printer with a self-signed certificate can appear as **Check certificate** before its model is known. Select it or enter its IP address manually. The plugin obtains the SHA-256 fingerprint using a TLS handshake without sending application data over that unverified connection.

1. Compare the entire fingerprint with an independently trusted copy of the printer certificate. Cancel if you cannot verify it.
2. Select **Trust this certificate** to query the printer using that exact certificate. Check the printer identity and media.
3. Choose **Apply** and **Save** to persist the fingerprint in the printer settings.

For this endpoint the exact certificate fingerprint replaces the usual CA and hostname checks. Other printers retain standard TLS verification. The plugin uses aiohttp to check the fingerprint on each new pinned connection before sending any HTTP request. A changed certificate blocks printing. Verify the replacement in **Find printers** before saving again. Editing the endpoint or changing the driver clears the selection. No container trust-store changes are needed.

## Generic IPP printing

1. Select the printer in **Find printers** and click **Apply**. Alternatively choose **Generic (IPP/IPPS)**, enter a private IPv4 address and set the port (usually 631). The optional URI defaults to `ipp://<address>:<port>/ipp/print`. For IPPS, keep the certificate hostname in the URI. The connection uses the configured IPv4 address.
2. Check the selected size. New IPP printers default to **Detect automatically (recommended)**. Existing manual selections are preserved. A4 and US Letter print one 100 × 62 mm label per sheet with a 10 mm offset from the upper left. The preview shows only the label. Other supported labels rotate as needed to fit the advertised media dimensions. Use **Find printers** again to refresh the manual list of supported sizes.
3. Choose **Check status** and print one sample before saving. Quick print and authorized API clients use the saved configuration.

For slow IPP prints, expand the connection diagnostics after a sample print. The request size includes IPP attributes. A completed upload does not prove that the printer accepted or printed the job. If the response times out, check the device before sending another label. The plugin never resends the job automatically.

Before each job the driver checks for an idle printer accepting jobs, a matching advertised media size and a compatible document format. The driver prefers compatible monochrome PWG Raster, then PDF, then Apple Raster (`image/urf`, W8 grayscale). Raster output requires 300 or 600 dpi. If a URF printer omits color capabilities, the driver assumes W8 and uses the reported resolution. Printer authentication and color-only URF are unsupported. No job is resent in another format.

**Loaded media.** The inspector, status check and print preflight read IPP `media-col-ready` (structured dimensions in hundredths of a millimetre) and `media-ready`. Automatic selection uses one unambiguous loaded size with a matching supported profile. If detection fails or multiple sizes are loaded, choose the correct size manually. A manual selection still blocks a reported mismatch.

If the printer reports only a width, confirm you have continuous media and enter the desired cut length under **Continuous media length**. Save it for Quick print and device clients. The printer must advertise a compatible size range. A width alone cannot identify the roll type. Clear the length to prevent width-only printing. A full fixed size takes precedence over a saved length.

Load a new preview or reopen Quick print after changing media. The plugin checks again before sending each job and stops if the size differs from the preview. Device clients get a fresh size before rendering. Detected sizes are never saved as a fallback.

**Optional SNMP lookup.** If IPP reports no size, enable **Check media via SNMP if IPP reports no size** in generic IPP settings and inspect the printer again. The plugin reads only `prtInputMediaName.1.1` using SNMPv1 (community `public`, UDP 161) from the printer address. This is separate from IPPS and unencrypted. Use only on trusted networks. Missing or unrecognized data leaves media selection manual. The printer must expose a metric size for this lookup to help. Printing still uses IPP.

**Fixed labels.** The inspector reads dimensions from advertised IPP media keywords and sends the matching original keyword. If loaded media is unavailable, check the physical stock manually. A user confirmed physical printing on a Brother QL-810W with an internal test build, including detection of 29 × 90 mm stock and rejection of a mismatched size. Automatic selection has been tested with simulated printer responses.

**Continuous media.** When the printer advertises minimum and maximum sizes, choose the custom size option and enter width across the roll and feed length in millimetres. Use up to two decimal places. The driver validates the dimensions again before sending a `media-col` collection. Device-specific roll widths, sensors and cutting options may restrict what works within the reported range. The plugin limits dimensions to 12–216 mm wide, 12–1000 mm long and 70,000 mm² total. Start with one sample.

Each request submits one IPP Print-Job. After acceptance, the plugin checks the same job ID with Get-Job-Attributes every 500 ms for up to 20 seconds within the remaining request budget. Only an explicit successful completion counts as confirmed. Missing status, warnings, errors or a timeout after acceptance keep the job unconfirmed. Check the printer before printing again. If the initial Print-Job response is lost, the outcome remains unknown. The plugin does not retry or maintain an offline queue.

## Dedicated RAW drivers

1. Open **Settings** and select **DYMO LabelWriter 450 Turbo (RAW + SNMP)**, **DYMO LabelWriter 550 Turbo (RAW)** or **Brother QL-720NW (RAW)**. Enter the printer’s IP address and RAW port. The default is `9100`. Check the port against your existing printer queue.
2. Select the roll that matches the package number and save the settings. Verify the DYMO roll number manually. For Brother, select a status method and verify the roll type and length manually. The printer cuts each label automatically.

| Roll | Width × length |
| --- | --- |
| 11354 / S0722540 (450 Turbo) | 57 × 32 mm (wide edge across the print head) |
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

Each confirmation sends one job. Clients may explicitly request one label through the API. There is no server-side subscription to spool creation, background queue or automatic retry. If the connection drops during printing, check the printer before trying again. When reporting an issue, include the roll number, firmware version, status and print head codes. Remove private QR data from any photos.

## Quick print

Open **Label Printer** to see the ten newest non-archived spools, sorted by creation time. Search the entire inventory by spool ID (for example `#154`), manufacturer, material or color. **Load more** extends the list. Changing the search clears the selection.

Select one or more spools to preview their labels. Previews load one at a time because FilaMan has a single rendering slot. If another client occupies the slot, the plugin retries the affected preview up to three times. Print requests are never retried automatically. The template defaults to your selected FilaMan spool preset. Changing it here only affects Quick print. **Print** sends one label per selected spool to the saved printer. Keep the page open until all attempts finish. A failure stops the sequence. Check the physical printer before repeating an uncertain job.

Use **Settings** for printer setup, sample labels, diagnostics and client access. Quick print requires `admin:plugins_manage` and `spools:read`. Device grants are separate. No filament editor or selection integration is installed.

## Client printing API

Label Printer exposes a client API independently of FilaScan. FilaMan users, API keys and devices can request one label when explicitly granted access. The caller decides when to request printing.

In the plugin page, configure the printer and use the client access section to grant an active identity access to specific spool templates. The administrator sharing a saved preset must own it and retain the required permissions. The built-in Default template can also be granted. Choose a default from the allowed templates. A grant never gives the client plugin administration rights. Registered devices with no assigned scope list can use their native device token and an explicit plugin grant. Users, API keys and devices with an explicit scope list still need `spools:read`. An empty list denies access. The grant applies only to the three client printing routes. Revoking a grant prevents further requests.

For devices use `Authorization: Device <token>`. Other clients use FilaMan's native session or API key authentication. Keep tokens out of logs and browser code. Use a scoped API key for external applications. The plugin uses its own saved printer configuration and does not accept a network address or raw printer commands from clients.

All paths below are relative to `/api/v1/label-printer`. Responses include `api_version: 1`.

- `GET /capabilities` lists the configured printer name, whether it is configured, permitted templates and the default template ID. It does not contact the printer. Template IDs are `default` or `preset:<id>`.
- `GET /status` checks the printer on demand. The status is `ready`, `busy`, `offline`, `unconfigured` or `unknown`, with a nullable `reason_code`. Status alone does not reserve the printer.
- `POST /print-spool` requests one label. Send a positive integer `spool_id`, a permitted `template_id` and a fresh UUIDv4 `request_id`. If the response is lost, check the printer before issuing a new request. An identical ID identifies the same attempt during the deduplication period. Do not retry automatically.

For example, the request body can be

```json
{"spool_id": 42, "template_id": "default", "request_id": "6f3a76a1-2db0-46ab-8c4b-5ca9ae52351f"}
```

A successful HTTP response includes the request ID, spool ID, template ID, `outcome` and nullable `reason_code`. The outcomes are

- `not_sent` means the plugin did not start sending the label.
- `sent_unconfirmed` means data was sent without reliable physical confirmation.
- `outcome_unknown` means printing may have started and the outcome is uncertain.
- `confirmed` requires reliable printer completion evidence.

HTTP 401 and 403 indicate authentication or authorization failures. HTTP 404 indicates an unavailable route or missing spool. HTTP 409 indicates conflicting reuse of a request ID. HTTP 422 indicates invalid input. Printer failures are returned as outcomes with reason codes such as `printer_busy`, `printer_offline`, `printer_unconfigured`, `template_unavailable`, `roll_mismatch`, `printer_error`, `transport_error` and `timeout`.

The plugin keeps request results for 24 hours to deduplicate requests from the same identity. A repeated request with identical data returns the stored result. An in-progress request returns `outcome_unknown` with `request_in_progress`. A server interruption never causes a print to be replayed. Check the physical printer before deliberately creating a new request after an uncertain result.

The server limits status checks to 10 seconds and print attempts to 35 seconds. Allow 15 seconds for status and 40 seconds for printing on the client. No offline queue or automatic retry is provided.

Administrators can manage grants through `GET /access`, `PUT /access` and `DELETE /access/{identity}`. These routes require a user account with `admin:plugins_manage`. Listing or saving grants also requires `spools:read`. Grants use identity IDs such as `device:1`, `user:1` or `api_key:1`. A grant specifies `identity`, `template_ids` and `default_template_id`.

Keep `plugin_state/label_printer.sqlite3` on persistent local storage alongside the settings file. It holds grants and request receipts. Expired receipts are removed on the next print request.

## Optional Spool Scanner integration

The [Spool Scanner plugin](https://github.com/MasonVX/spool-scanner-plugin) handles imports. Compatible [Spool Scanner firmware](https://github.com/MasonVX/spool-scanner-firmware) calls the printing API directly. The scanner can request a label for an existing spool or automatically request one after the first confirmed online creation of a spool. Automatic printing is off by default. Rescans, moves and offline synchronization do not trigger printing. Grant the registered device access to a template under **Client printing access**. On the scanner, open **Label printer**, choose that template and enable **On creation** if desired. Check the scanner's own setup instructions for its available options. Automatic printing is a client action, so this plugin does not watch for spool creation. An uncertain print must be checked before a new manual request.

## DYMO LabelWriter 450 Turbo with DYMO Print Server

This driver targets a USB printer attached to an external DYMO Print Server. Select the 450 Turbo manually, enter the print server address and RAW port (default TCP 9100), select the physical roll and save. Switching from the 550 Turbo requires changing the driver. The server cannot verify the model or roll for this profile.

**Check status** reads only `hrPrinterStatus.1` and `hrPrinterDetectedErrorState.1` using SNMPv1 on UDP 161 with community `public`. No RAW connection is opened during this check. Each print repeats the check. Only idle (3) with no reported error bits allows sending. An empty error string is accepted because the server returns it even when idle. It does not guarantee that labels are loaded. Some servers alternate between idle (3) and unknown (2). Only an unknown state without error bits triggers up to two additional status checks, one second apart. Diagnostics show the sequence. Persistent unknown, busy, missing or malformed responses and reported errors block printing.

Start with one sample and check orientation, margins, feed and QR readability. The driver sends one 300 dpi raster job without a RAW status query. The server does not confirm physical output. Check the printer before retrying an unconfirmed job. Print data is never retried or queued offline.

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
- **Wait for print confirmation** (20 seconds for Brother, 5 for DYMO 550 Turbo). The label may already have printed. Inspect the printer before retrying.

## Appearance

When embedded in FilaMan, Label Printer uses the active theme and reads selected CSS variables from the same-origin host. It follows changes between Brand, Dark and Light. The local `/plugin-fonts.css` stylesheet provides Space Grotesk. Standalone pages and older installations can fall back to built-in colors and system fonts.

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

Run `node tests/quick-frame.cjs` to exercise spool search, preview and printing with simulated responses. Run `node tests/plugin-frame.cjs` with Chrome and `playwright-core` installed to exercise confirmation, cancellation and simulated printing inside the FilaMan iframe sandbox.

Run `node tests/theme-frame.cjs` to check the embedded themes, live color overrides and standalone fallback. This test also needs the FilaMan frontend checkout with its installed dependencies. Set `FILAMAN_FRONTEND` if it is outside `../filaman-system/frontend`.

The optional integration check requires an adjacent FilaMan checkout with its backend dependencies, Node.js and built SVG label renderer. It uses in-memory SQLite and sends no jobs to a printer.

```sh
PYTHONPATH=../filaman-system/backend python scripts/check_filaman.py dist/label-printer-1.1.0.zip
```

Use Semantic Versioning. Choose the next patch for fixes, minor for compatible features, or major for breaking changes. Keep internal test builds on that target version with increasing suffixes such as `1.1.1-dev1` and `1.1.1-dev2`. Set the same version in both manifests and build locally without a tag. Remove the suffix for the stable release. Never advance the patch number just to share another test ZIP.

GitHub Actions runs tests on pull requests and pushes to `main`, builds the ZIP twice, compares both files and verifies the SHA-256 checksum. To publish a release, match the versions in `plugin.json` and `pyproject.toml`, then push a new tag such as `label-printer-v1.1.0`. The release job publishes the tested ZIP and checksum.

## References

- [Brother QL-720NW Raster Command Reference](https://download.brother.com/welcome/docp000698/cv_ql600710720_eng_raster_102.pdf)
- [FilaMan label API](https://github.com/Fire-Devils/filaman-system/blob/main/docs/label-api.md)
- [DYMO LabelWriter 450 Series Technical Reference](https://download.dymo.com/dymo/technical-data-sheets/LW%20450%20Series%20Technical%20Reference.pdf)
- [DYMO Print Server User Guide](https://download.dymo.com/dymo/user-guides/Print_Server/LWPrintServer_UserGuide_en-US.pdf)
- [DYMO LabelWriter 550 Series Technical Reference](https://download.dymo.com/dymo/user-guides/LabelWriter/LW550Series/LW%20550%20Technical%20Reference.pdf)
- [DYMO Linux driver](https://github.com/dymosoftware/Drivers/tree/main/LW5xx_Linux/src/lw)

Independent project licensed under the [MIT License](LICENSE).
