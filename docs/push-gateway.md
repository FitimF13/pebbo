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

The import test in `core/tests/test_pushgateway.py` starts a separate Python interpreter without site startup hooks. The child runs in a temporary directory with an empty `PEBBO_DATA_DIR` of its own. Only Windows also needs `SYSTEMROOT` from the parent environment. Before importing the gateway the child installs and checks its own audit hook to block Python socket creation and name resolution, including loopback.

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
| `collapse` | Optional. Omission and `null` both mean no replacement key | `null` or 1 to 64 characters of `A-Z a-z 0-9 _ -` |

The gateway never looks into the ciphertext and passes it on unchanged. It takes no address of a provider from a request: a delivery path is one of two fixed names, and neither `target` nor any other value can be a URL.

The gateway keeps, in memory and only for a limited time:

- per grant: the instance id, the provider, when the grant ends, and keyed hashes of the credential and of the device's address,
- per grant: the rate window and count of active and waiting requests. The counters disappear with the grant once its last request finishes,
- per open or accepted notification: a keyed hash of its grant and id. Open attempts keep their place until they finish. Accepted ids occupy capacity until their original TTL ends, even if the grant is revoked. Expired acceptances are discarded on the next lookup,
- per provider: the kind of its last answer.

The gateway retains no credential, device address or ciphertext after processing. The test providers record synthetic calls in memory for assertions. The key of the hashes exists only in the running process.

## Grants

A grant allows one instance to send to one device through one provider. It is issued by code in the gateway's process (`gateway.grants.issue`), which returns a random credential once. A request carries it as `Authorization: Bearer …`.

- A grant lives for at most one hour. By default at most 64 exist at a time.
- `gateway.grants.revoke` withdraws one grant, `revoke_instance` all grants of an instance. If a grant is explicitly withdrawn while a request is queued, the request gets `unauthorized` without a retry hint when it leaves the queue, even if the wait limit has passed.
- A request whose instance, provider or device differs from its grant is refused with `forbidden`, and the provider is not called.
- A missing, unknown, expired or revoked credential gets the same answer, `unauthorized`.
- When a provider reports that a device is no longer registered, the gateway revokes that grant itself.

The gateway checks the grant and active delivery path before reading a body, after queueing, before looking up a duplicate and before each attempt. The lifetime starts at admission, so queueing and reading count even though the exact TTL arrives in the body. Revocation and expiry prevent new attempts. If a grant lapses during a provider call the caller gets `unauthorized`. The gateway cannot recall a call already made.

These grants are for a local test instance. How a real instance proves that it may send to a device is decided with the provider adapters and the integration into the core.

## Limits

`GatewayLimits` requires positive finite values and whole numbers for counts, sizes and notification TTL. The two lifetimes are capped at one hour, the body at 8192 bytes and the ciphertext at 3072 bytes. A smaller body budget must fit the configured maximum ciphertext in base64 with compact required fields and the shortest ids. Longer metadata can still exceed that budget. The bearer limit must accommodate the 43-character credential and cannot exceed 128 characters.

| Limit | Default |
| --- | --- |
| Request body | 8192 bytes. A larger `Content-Length` is refused without reading. A body without a length, or with a wrong one, is cut off at the first piece that exceeds the limit |
| Time to read a body | Up to 5 seconds, capped by the remaining grant lifetime and the time left under the maximum notification TTL |
| Requests per grant | 30 in 60 seconds, whatever their outcome |
| Concurrent requests | 8 active across both providers, including body reads and retry pauses. Up to 16 more wait for at most 2 seconds without reading. Each grant has at most 2 active and waiting requests combined |
| Calls to a provider per request | 3, with pauses of 0.5 and 1 second. Each call has at most 10 seconds or the remaining notification lifetime, whichever is shorter |
| Remembered notification ids | 4096 open and accepted ids combined |

The HTTP and in-process paths share the same capacity. A full queue gets `busy` before a body is read. The gateway checks the clock again when a waiting request gets a place. If a deadline has passed, it returns the place immediately without reading or sending. Cancellation, timeout and failure also release the place. A future host must bound connections, headers, buffering and unauthenticated traffic per address before the application.

Before queueing and again before reading, `submit` chooses the earliest deadline. A later deadline cannot change the result, even if the event loop resumes late or a reader takes time to clean up after cancellation. Ties go to the grant (`unauthorized`), then the notification (`expired`), then the queue (`busy`) or read limit (`timeout`). The body timeout starts when a place becomes available. The notification lifetime includes queueing. For a streamed request the gateway uses the maximum lifetime until it can check the actual TTL in the body.

Readers must cooperate with asyncio cancellation. A reader can supply a request or report `invalid_request`, `too_large` or `timeout`. Only the gateway can report a provider outcome. If the gateway timer cancels a read, an exception during cleanup leaves the original deadline result intact. Other reader exceptions follow the internal error path. A caller's cancellation propagates even if the reader fails during cleanup or returns a request instead.

`Task.cancel()` requests a `CancelledError` on the next event loop turn. Acquiring a free place can complete without yielding. When `Task.cancelling()` is positive, `submit` yields once before admission so a pending cancellation reaches the caller before the reader runs. Catching an earlier cancellation can leave the count positive. In that case the yield completes normally and the same task can submit again. The gateway never clears the caller's cancellation count.

## Answers

Every answer is `{"outcome": "<name>"}`, with `retry_after` in seconds where it helps. No answer repeats anything a client sent.

| Outcome | Status | Meaning |
| --- | --- | --- |
| `accepted` | 200 | The provider took the notification |
| `duplicate` | 200 | The provider previously accepted this id under the same grant and its original lifetime has not ended |
| `pending` | 503 | This id under the same grant is still in progress. No acceptance is known. Try again after the indicated delay if still relevant |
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

The gateway repeats a call only when the provider was unreachable, failed, timed out or asked to slow down. It never repeats a final answer. By default a pause over 4 seconds or one that would reach the end of the grant or notification lifetime yields `retry` with a hint of at most 300 seconds. A very large positive integer delay gets the maximum hint. Negative or non-finite delays are ignored. Each attempt carries the remaining whole seconds, with a minimum of one for the final fraction of a second. The local timeout still uses the remaining fraction. Timeouts rely on the adapter cooperating with cancellation.

Each client repeat counts against the rate limit. Neither `pending` nor `duplicate` starts another call. An open id stays reserved across pauses and even past its TTL until the attempt finishes or cancellation completes. A late acceptance can be reported to the original caller but cannot extend the id's lifetime. A failed or cancelled attempt releases its id.

The scope is one grant and one id in one process. Two devices may use the same id independently. A new grant, even for the same device, starts a new scope and a fresh rate window. Rotation, restarts and uncertain provider outcomes can therefore lead to repeated delivery. End-to-end duplicate handling belongs to [issue 72](https://github.com/FitimF13/pebbo/issues/72). Neither the gateway nor a provider can promise exactly-once delivery.

## Off by default, control and health

- A gateway built without providers sends nothing and answers `disabled`. Each delivery path is switched on by handing the gateway an object for it. Only the stand-ins in `pebbo.pushgateway.fakes` exist.
- `gateway.pause()` prevents new attempts while paused, including repeats. `gateway.resume()` continues. `gateway.disable("apns")` switches one path off.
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
