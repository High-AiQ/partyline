# Push notifications

A captain can reach people who are away from the chat. A person adds a provider, turns
notifications on for a line, and that line's captain calls the `notify` tool.

## Providers

People manage providers under `/api/settings/notification-providers`. Each has a unique `name`, a
`kind`, an `enabled` switch and a `config`. Secrets are referred to by the name of a
[`PARTYLINE_SECRET_*`](credentials.md#secrets-only-the-server-may-use) variable, never stored.

| `mqtt` key | Default | Meaning |
| --- | --- | --- |
| `host`, `port` | required, `1883` | the broker |
| `username`, `password_env` | empty | login; a password needs a username |
| `topic_prefix` | `partyline` | start of the default topic |
| `qos` | `1` | `0`, or `1` to wait for the broker's acknowledgement |
| `retain`, `tls` | `false` | retained message; verified TLS |
| `timeout_s` | `5` | the whole exchange, at most 20 |

| `webhook` key | Default | Meaning |
| --- | --- | --- |
| `url` | required | receives the payload as a JSON POST; any 2xx answer is a delivery |
| `secret_env` | empty | sent as `Authorization: Bearer <secret>` |
| `auth_header` | `Authorization` | another header receives the bare secret, without `Bearer` |
| `headers` | none | extra plain headers; credentials are refused here |
| `timeout_s` | `5` | at most 20 |

Both send `title`, `message`, `severity`, `line`, `conv_id`, `source`, `status`, `group`,
`deep_link`, `data` and `timestamp`. `POST .../{provider_id}/test` sends a real ping; over MQTT it
goes to `<topic_prefix>/test`.

## A line's settings

`PUT /api/conversations/{conv_id}/notifications` takes `enabled`, `provider_id`, `topic` and
`rate_limit_per_hour` (default 10, `0` for no limit). Fields left out keep their value. Without a
`provider_id` the oldest enabled provider is used. The topic is the one given in the push, then
the line's, then `<topic_prefix>/<line name>/notify`.

## Answers

A push that is not sent is an ordinary answer, not an error:

| `skipped` | Why |
| --- | --- |
| `disabled` | notifications are off for the line |
| `no_provider` | no enabled provider serves the line |
| `deduped` | the key was delivered within its cooldown at this severity or higher |
| `rate_limited` | the line reached its deliveries for the past hour |

A `dedupe_key` drops repeats for `cooldown_minutes`; with the default of 0 it drops none. An
`idempotency_key` protects a retry: it is used when there is no `dedupe_key`, and lasts 5 minutes
unless `cooldown_minutes` is set.

An unreachable provider answers `notified: false` with an `error`, and the key can be retried at
once. Every attempt past the settings check is in the line's delivery log.

## Adding a provider kind

Add a configuration model and a class with `send` and `test`, then one entry in `KINDS` in
`partyline/notification_providers.py`.
