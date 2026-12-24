# Push gateway

The push gateway forwards encrypted notifications to a push provider for phones whose app is closed (decisions 32 and 92). This page describes the first part: the gateway itself, checked against stand-in providers inside the test process (decision 131).

**No notification reaches a phone yet.** What exists is the package `pebbo.pushgateway` and its tests. It has no adapter for a real provider, is not started by anything, and the core does not use it.

## What exists and what does not

| Exists | Does not exist yet |
| --- | --- |
| The gateway's rules: who may send, how much, how often, and how a provider's answer is classified | Adapters for Apple Push Notification service and for Android. They follow separately, each with its documented host |
| An ASGI application with `POST /v1/send` and `GET /v1/health`, used inside the process | A listener, a command to start it, a container, a deployment, a host name or any configuration |
| Short-lived grants in memory, issued and revoked by code in the same process | A way for a core or a phone to obtain a grant, and grants that survive a restart |
| Stand-in providers that answer what a test tells them | Encryption of notifications, registration of phones and sending from the core ([issue 72](https://github.com/FitimF13/pebbo/issues/72)) |

Nothing here contacts another computer, and no account, key or certificate of a provider is involved.

## Separation from the core

The gateway is a service of its own that happens to live in the core's source tree, so it shares the checks and the locked dependencies.

- It imports the standard library, Starlette and itself. It imports nothing else from `pebbo`: no store, no people, no settings, no network guard, no access rules.
- Nothing in the core imports it. The core's listener, `LocalAccess` and the network guard are unchanged.
- It opens no database, file or socket. Everything it knows is in the memory of its process and is gone after a restart.
- It adds no dependency. Hashing and random values come from the standard library (`hmac`, `hashlib`, `secrets`); the package contains no cryptography of its own and never decrypts anything.

Tests enforce the first three points (`core/tests/test_pushgateway.py`).

## What the gateway sees

A request is one JSON object. Unknown keys, repeated keys and anything but whole numbers are refused.

| Key | Content | Bounds |
| --- | --- | --- |
| `v` | Version of the request | `1` |
| `instance` | Random id of the sending instance | 16 to 64 characters of `A-Z a-z 0-9 _ -` |
| `provider` | Delivery path | `apns` or `android` |
| `target` | The device's address at its provider, as the provider issued it | 16 to 512 characters of `A-Z a-z 0-9 _ : . -` |
| `id` | Random id of this notification | Like `instance` |
| `ciphertext` | The notification, encrypted for the phone, as base64 | 1 to 3072 bytes after decoding |
| `ttl` | Seconds the notification is worth delivering, counted from its arrival | 1 to 3600 |
| `collapse` | Optional. Notifications with the same key replace each other on the device | 1 to 64 characters of `A-Z a-z 0-9 _ -` |

The gateway never looks into the ciphertext and passes it on unchanged. It takes no address of a provider from a request: a delivery path is one of two fixed names, and neither `target` nor any other value can be a URL.

The gateway keeps, in memory and only for a limited time:

- per grant: the instance id, the provider, when the grant ends, and keyed hashes of the credential and of the device's address,
- per grant: how many requests arrived in the current window and how many are in work,
- per accepted notification, until its lifetime ends: a keyed hash of its id,
- per provider: the kind of its last answer.

It keeps no credential, no device address, no ciphertext and no list of people or households. The key of the hashes exists only in the running process.

## Grants

A grant allows one instance to send to one device through one provider. It is issued by code in the gateway's process (`gateway.grants.issue`), which returns a random credential once. A request carries it as `Authorization: Bearer …`.

- A grant lives for at most one hour, and at most 64 exist at a time.
- `gateway.grants.revoke` withdraws one grant, `revoke_instance` all grants of an instance.
- A request whose instance, provider or device differs from its grant is refused with `forbidden`, and the provider is not called.
- A missing, unknown, expired or revoked credential gets the same answer, `unauthorized`.
- When a provider reports that a device is no longer registered, the gateway revokes that grant itself.

The grant, the pause switch, the provider and the notification's lifetime are checked when a request arrives and again after every wait: when a place in work became free and before every repeat. A request that waited is not sent when any of them changed in between.

These grants are for a local test instance. How a real instance proves that it may send to a device is decided with the provider adapters and the integration into the core.

## Limits

All limits are fields of `GatewayLimits`, and all of them are finite.

| Limit | Default |
| --- | --- |
| Request body | 8192 bytes. A larger `Content-Length` is refused without reading. A body without a length, or with a wrong one, is cut off at the first piece that exceeds the limit |
| Time for a client to send its body | 5 seconds |
| Requests per grant | 30 in 60 seconds, whatever their outcome |
| Requests in work | 2 per grant and 8 in total. Up to 16 more wait for at most 2 seconds |
| Calls to a provider per request | 3, with pauses of 0.5 and 1 second, and 10 seconds for each call |
| Remembered notification ids | 4096 |

The credential is checked before the body is read, so a request without a valid grant has no body as far as the gateway is concerned. The size of the headers is limited by the server in front of the application, not by the gateway.

Requests without a valid grant are not rate limited by the gateway itself. A deployment has to limit them per address in front of it.

## Answers

Every answer is `{"outcome": "<name>"}`, with `retry_after` in seconds where it helps. No answer repeats anything a client sent.

| Outcome | Status | Meaning |
| --- | --- | --- |
| `accepted` | 200 | The provider took the notification |
| `duplicate` | 200 | This id was already accepted or is being sent. The provider was not called again |
| `retry` | 503 | The provider was unreachable or throttled, also after the gateway's own repeats. The same id may be sent again |
| `gone` | 410 | The device is no longer registered with the provider. Its grant is revoked |
| `rejected` | 422 | The provider will never take this notification |
| `expired` | 410 | The lifetime ended before the notification could be sent |
| `unauthorized` | 401 | No valid grant |
| `forbidden` | 403 | The grant is for another instance, provider or device |
| `invalid_request` | 400 | The request does not have the form above |
| `too_large` | 413 | The body exceeds the limit |
| `timeout` | 408 | The body arrived too slowly |
| `rate_limited` | 429 | The grant used up its window |
| `busy` | 503 | Too many requests in work |
| `disabled` | 503 | The gateway is paused or the provider is not switched on |
| `provider_refused` | 502 | The provider refused the gateway itself, for example its credentials. Only the operator can fix this |
| `internal_error` | 500 | An error inside the gateway |

**`accepted` is not a delivery.** It means that the provider took the notification. The provider may still drop it, the phone may be off for longer than the lifetime, and nobody has read anything. The gateway learns nothing about what happens on the phone, so the core must keep treating a reminder as open until the phone acknowledges it (see [delivering reminders](delivery.md)).

### Repeats

The gateway repeats a call only when the provider was unreachable, failed, did not answer in time or asked to slow down. It never repeats a final answer. A repeat does not happen when the pause would be longer than 4 seconds or would end after the notification's lifetime; the client then gets `retry` with a hint of at most 300 seconds. A provider's own wish to wait is used when it is a finite time, and ignored otherwise.

Repeats by the client are separate: an id that was not accepted may be sent again and counts against the grant's rate limit like any other request. An accepted id is recognised until its lifetime ends.

## Off by default, control and health

- A gateway built without providers sends nothing and answers `disabled`. Each delivery path is switched on by handing the gateway an object for it. Only the stand-ins in `pebbo.pushgateway.fakes` exist.
- `gateway.pause()` stops all sending, also for requests that are waiting. `gateway.resume()` continues. `gateway.disable("apns")` switches one path off.
- `GET /v1/health` needs no credential and returns `{"status": …, "providers": {"apns": …, "android": …}}`. The status is `ok`, `degraded`, `paused` or `disabled`; a provider is `ready`, `throttled`, `failing` or `disabled`, judged by its last answer. Asking for it calls no provider, and it contains no counts, ids or addresses.

These controls are calls inside the process. There is no path over HTTP to issue or revoke a grant or to pause the gateway.

## Logs and errors

The gateway logs to the standard `logging` logger `pebbo.pushgateway`. A line contains an outcome from the table above, the fixed name of a provider and the number of calls, for example `push outcome=accepted provider=apns attempts=1`. When a provider or the gateway fails, only the type of the error is logged, because its text could contain an address or content.

Credentials, device addresses, instance ids, notification ids, collapse keys and ciphertext appear in no log line, no answer and no text form (`repr`) of the gateway's objects. A test sends all of them through the gateway and searches the logs, the answers, the text forms and the gateway's memory for them.

## The interface for providers

A delivery path implements one method (`pebbo.pushgateway.providers.PushProvider`):

```python
async def send(self, push: ProviderPush) -> ProviderResult: ...
```

`ProviderPush` carries the device's address, the ciphertext, the remaining lifetime in seconds and the optional collapse key. `ProviderResult` is one of `accepted`, `rejected`, `gone`, `throttled`, `unavailable` or `refused`, with an optional time to wait. One call is one attempt. An error or an answer of another kind counts as `unavailable`.

## Trying it locally

The focused tests need no network and no other service:

```sh
cd core
uv run pytest tests/test_pushgateway.py
```

They reach the application inside the process, piece by piece, without a listener. The same works by hand:

```python
from pebbo.pushgateway import PushRequest
from pebbo.pushgateway.fakes import local_test_gateway

gateway, providers = local_test_gateway()
grant = gateway.grants.issue(
    instance="instance-synthetic-01", provider="apns", target="synthetic-device-0001", ttl=600
)
request = PushRequest(
    instance="instance-synthetic-01",
    provider="apns",
    entry="entry-synthetic-0001",
    ttl=60,
    target="synthetic-device-0001",
    ciphertext=b"opaque bytes",
)
result = await gateway.submit(grant.credential, request)  # inside a coroutine
```

A gateway belongs to one event loop.

## Limits of this part

- It was checked only against stand-ins inside the test process. No real provider, account, key, device or network was involved, and nothing was measured under load.
- Self-hosting, keys, readiness of a deployment, rotation of provider credentials and rollback are not described, because there is nothing to deploy yet. They belong to the provider adapters.
- Grants do not survive a restart and cannot be obtained from outside the process.
- Whether a notification's size fits a real provider is the adapter's concern. The limit here only keeps requests small.
- Requests without a valid grant are answered cheaply but are not limited per address.
