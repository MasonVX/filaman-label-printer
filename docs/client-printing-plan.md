# Client-initiated spool label printing

The Label Printer API provides a shared interface for FilaMan clients. The plugin works without FilaScan or FilaScan Import. Clients choose when to request a label. The server does not subscribe to spool changes.

## Ownership and access

The plugin owns printer configuration, stock, template permissions, rendering, driver selection, status checks and serialized dispatch. Plugin administrators grant access to specific identities and spool templates. Registered devices with no assigned scope list can use their native device token and an explicit plugin grant. Users, API keys and devices with an explicit scope list still need `spools:read`. An empty list denies access. The grant applies only to the three client printing routes. Saved presets must belong to the administrator who shares them, who must retain the required permissions. Devices use FilaMan device tokens. Never store a personal API key on a scanner.

## API v1

The base path is `/api/v1/label-printer`.

- `GET /capabilities` returns the API version, printer name, configured state, permitted templates and default template ID. Discovery does not contact the printer.
- `GET /status` performs a bounded live check. Status is `ready`, `busy`, `offline`, `unconfigured` or `unknown`, with a nullable reason code.
- `POST /print-spool` takes a positive integer `spool_id`, a permitted string `template_id` and a UUIDv4 `request_id`. Each request represents one label. The response includes the IDs, API version, outcome and nullable reason code.

The built-in template ID is `default`. Saved template IDs use `preset:<id>`. Grants are managed through the plugin page or the admin-only `GET /access`, `PUT /access` and `DELETE /access/{identity}` endpoints.

Authentication uses FilaMan's native device, API key or session authentication. HTTP 401 and 403 indicate authentication and authorization failures. HTTP 404 indicates an unavailable route or missing spool, 409 conflicting reuse of a request ID and 422 invalid input. Printer failures are reported as business outcomes.

## Delivery and time limits

The outcomes are `not_sent`, `sent_unconfirmed`, `outcome_unknown` and `confirmed`. A successful socket write alone cannot confirm physical output. Check the physical printer before deliberately requesting another label after an uncertain result.

Request IDs are deduplicated per identity for 24 hours. An identical request returns the stored result. An in-progress request returns `outcome_unknown` with `request_in_progress`. A server interruption never causes a print to be replayed.

The server has a 10-second status limit and a 35-second print limit. Clients should allow 15 and 40 seconds respectively. There is no offline print queue, automatic retry, reconnect printing or startup replay.

## Planned FilaScan client

1. Discover the plugin independently of FilaScan Import. In the swipe-up status sheet show a Label printer submenu when supported. Show the printer, status, template and a per-device Print on new spool toggle, off by default.
2. Trigger once after a live, authoritative created result with a valid spool ID. Exclude existing, updated, ambiguous or replayed results, rescans, moves and offline synchronization. Check the origin of the operation even when replay returns created.
3. Add Print label to the spool overflow menu. Confirm the spool and template, allow a one-time override, disable repeated taps during submission and show the result without blocking the main UI. Manual printing remains available when automation is off.
4. Keep printing asynchronous and independent of the heartbeat. Preserve inventory synchronization and report print failures separately. Start with simulator fixtures and update translations and UI flow coverage.

Firmware integration and physical printer acceptance are tracked separately.
