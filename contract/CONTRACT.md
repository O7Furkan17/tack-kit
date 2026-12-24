# tack-kit wire contract 0.2.0

This specification defines the wire between a tack-kit server and a tack-kit
client: the event log, the HTTP routes, the stream and the error model.

**Source of truth.** The Pydantic models in `python/src/tack_kit/contract/`
define the structure. Two files are generated from them and committed:

- `contract/schema/contract.schema.json`: a closed JSON Schema 2020-12 bundle,
  used by producers and CI. Its root only holds the definitions: validate a
  record or body against the definition of its type, resolved against the
  schema's `$id`, for example `urn:tack-kit:contract:0.2.0#/$defs/EventRecord`;
- `typescript/core/src/contract.gen.ts`: the TypeScript types, generated from
  that schema.

`pnpm contract:generate` regenerates both, together with the golden fixtures in
`contract/fixtures/`. `pnpm contract:check` fails when any of them differs from
what the models produce. This specification defines **behaviour**. When it
disagrees with the schema on **structure**, the schema wins; on behaviour, this
specification wins.

**Keywords.** MUST, MUST NOT, SHOULD, SHOULD NOT and MAY are used as in
[RFC 2119](https://www.rfc-editor.org/rfc/rfc2119).

**Roles.** "Server" means a tack-kit server; the reference server is the Python
package `tack-kit`. "Client" means any consumer of the wire; the reference
client is `@tack-kit/client` together with `@tack-kit/core`. "App" means the
host application that uses tack-kit and registers its own card kinds, intents
and handlers.

## Contents

1. [Purpose and versioning](#1-purpose-and-versioning)
2. [Conventions](#2-conventions)
3. [Event and record](#3-event-and-record)
4. [Event types](#4-event-types)
5. [Ordering and lifecycle](#5-ordering-and-lifecycle)
6. [Cards](#6-cards)
7. [Routes](#7-routes)
8. [Streaming](#8-streaming)
9. [Errors](#9-errors)
10. [Conformance](#10-conformance)
11. [Departures from AG-UI](#11-departures-from-ag-ui)
12. [Not in this version](#12-not-in-this-version)
13. [Examples](#13-examples)

---

## 1. Purpose and versioning

### 1.1 What the contract covers

- **Events.** Each conversation has one append-only log of AG-UI 1.0 events.
  Each event has a strictly increasing, gap-free `seq`.
- **Routes.** HTTP routes for conversations, typed turns, intents, card
  answers, cancel, capabilities and health.
- **Streaming.** One SSE stream per conversation that resumes from a `seq`
  cursor, plus a polling route that returns the same records.
- **Errors, limits and trust rules.** One error body, the size and rate
  limits, and what each side may trust.

The contract does **not** cover authentication schemes, storage, model calls,
the meaning of app-defined card kinds, intents or `CUSTOM` names, or visual
design.

**Relation to AG-UI.** Every tack-kit event is a valid AG-UI 1.0 event: it
validates against the AG-UI schema vendored at
[`contract/vendor/ag-ui/schema.json`](vendor/ag-ui/schema.json) and carries no
extra top-level field. The whole log, read in `seq` order, is also a valid
AG-UI event stream: runs follow one another, never overlap, and every event
sits inside a run.

The **transport** differs from AG-UI's HTTP binding: the routes that accept a
turn (typed text, intent, card answer) answer `202` for a new turn, and one
long-lived, resumable stream per conversation carries every run.
A stock AG-UI `HttpAgent` needs a thin adapter. §11 lists every departure from
AG-UI.

### 1.2 Terms

| Term         | Meaning                                                                                                                                                   |
| ------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Conversation | A chat thread that belongs to one caller and one `scope`. It owns one event log.                                                                          |
| Caller       | The identity the app's authenticator returns for a request (§7.0). It owns conversations (§2.9) and is the unit of the per-caller limits (§2.7).          |
| Scope        | A string the app chooses to keep its chat surfaces apart, for example `help-panel` or `page:42`. It is a claim by the caller, not proof of access (§2.9). |
| Event log    | The append-only list of `EventRecord {seq, event}` of one conversation.                                                                                   |
| Append       | A set of records committed together in one transaction. Readers see all of them or none.                                                                  |
| Turn         | One unit of server work, started by typed text, an intent, a card answer or the server itself. **A turn is an AG-UI run**: `turnId == runId`.             |
| Card         | An interactive prompt from the server that the user answers with an action. On the wire it is an AG-UI activity.                                          |
| Intent       | A named turn started by a UI action instead of typed text.                                                                                                |
| Capability   | An entry the server lists, for example in a "+" menu, that the UI turns into an intent.                                                                   |

### 1.3 Name and version

- **Contract name:** `tack-kit`. **Contract version:** `0.2.0`, exported as
  `CONTRACT_VERSION` from the Python package `tack_kit` and from
  `@tack-kit/core`.
- **Schema `$id`:** `urn:tack-kit:contract:0.2.0`.
- The contract version is **separate from package versions**. A package bug
  fix does not change the contract version. A package that implements the
  contract states which contract version it implements.
- Version strings match
  `^(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})$`. A
  part has at most 15 digits, so a JavaScript reader holds it exactly (§2.4)
  and never takes two different versions for one.

### 1.4 Compatibility rules (semver 0.x)

While the contract is 0.x, two sides are **compatible** when they share
`MAJOR.MINOR`. From `1.0.0` on, they are compatible when they share `MAJOR`.

| Change                                                                                                                 | 0.x bump  |
| ---------------------------------------------------------------------------------------------------------------------- | --------- |
| A new optional field on a **response body** or on `EventRecord`                                                        | patch     |
| A new optional key under `metadata["tack-kit"]` of an event, or a new optional field in card `content`                 | patch     |
| A new route, a new error code, a new `tack-kit.*` CUSTOM name, a new AG-UI event type that tack-kit starts to emit     | patch     |
| A new value in an **open set** (table below)                                                                           | patch     |
| A removed or renamed field; a field made required; a changed meaning or type; a changed ordering rule; a tighter limit | **minor** |
| **Any new request field**, even an optional one, because servers reject unknown request fields (§2.6)                  | **minor** |
| A new value in a **closed set**                                                                                        | **minor** |

A new **top-level** field on an event is impossible: AG-UI events are closed.
New per-event data goes only into `metadata["tack-kit"]`, card `content` or a
CUSTOM `value`.

**Open sets.** Readers MUST accept values they do not know and apply the
fallback. Lifecycle events are never skipped because of an unknown open-set
value.

| Open set         | Where                                                                          | Reader fallback                                                                                |
| ---------------- | ------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------- |
| Event `type`     | `event.type`                                                                   | Advance the cursor, draw nothing, pass the event to the app's event callback.                  |
| CUSTOM `name`    | `CUSTOM.name`                                                                  | Pass to the app's event callback; never draw.                                                  |
| Card kind        | `ACTIVITY_SNAPSHOT.activityType`                                               | The app's fallback renderer, or nothing. The summary line is still drawn (§6.5).               |
| Card action role | `content.actions[].role`                                                       | Treat as `secondary`.                                                                          |
| Card state       | `content.state`                                                                | Keep the item at its position with view `hidden` and only its `state`; it cannot be answered.  |
| Run source       | `metadata["tack-kit"].source` on `RUN_STARTED`, `info.source` in `turn_queued` | Treat as `server`: no chip, no pending item. Use `clientTurnId` if it is present and a string. |
| Run outcome      | `RUN_FINISHED.outcome.type`                                                    | The run ended; the turn status is `succeeded`.                                                 |
| Dequeue reason   | `turn_dequeued.reason`                                                         | Treat as `cancelled`.                                                                          |
| Turn status      | `TurnAccepted.status`, `CancelResult.status`, `SendNowResult.status`           | Treat as `running`.                                                                            |
| Error code       | error body `code`, `RUN_ERROR.code`                                            | Show `message`; act on the HTTP status.                                                        |

Every other enum is **closed**, in particular `TEXT_MESSAGE_START.role`
(`user`, `assistant`). A closed-set violation makes the event invalid (§2.6).

The contract is **closed to apps**: an app cannot add event types or fields. It
extends the contract only through `CUSTOM` (name and value), card `data`,
intent and card `args`, `pageContext` and conversation `context`.

### 1.5 Version negotiation

1. **Every HTTP response**, including errors and the SSE response, carries
   `Tack-Kit-Contract: <version>`.
2. **`GET /health`** returns `contract` (the version the server speaks by
   default) and MAY return `contracts: string[]`, every version it serves
   (§7.8). The client calls it once at startup.
3. **Every client request** carries `Tack-Kit-Contract: <client version>`.
   - A malformed value (§7.0 says how the header is read) answers
     `400 contract_unsupported`.
   - When the server serves a version compatible with the requested one
     (§1.4), it answers in one and echoes it in the response header: the
     highest it serves in the requested `MAJOR.MINOR`, or, when it serves none
     there, the highest compatible one. Otherwise it answers
     `400 contract_unsupported`.
   - When the header is absent, the server serves its default version. This
     keeps curl and native `EventSource` working.
   - A `400 contract_unsupported` names the server's default version in its
     `Tack-Kit-Contract` response header.
   - **`GET /health`** ignores the request header: it never answers
     `400 contract_unsupported`, and every `/health` response names the
     server's default version.
4. **Client behaviour.**
   - The **negotiated version** is the version the server answers the client
     in. From the versions `/health` reports (`contract` and every entry of
     `contracts`), the client takes the one point 3 makes the server answer
     in: the highest that shares its own `MAJOR.MINOR`, or, when none does,
     the highest one compatible with it (§1.4). While the contract is 0.x the
     second case cannot arise. Versions compare numerically, part by part:
     `0.1.10` is above `0.1.9`. Entries that are not version strings (§1.3)
     are ignored. The client takes the versions of `/health` from its body and
     does not check its response header.
   - Until `/health` has chosen a version, the first compatible response
     header gives the negotiated version. The `/health` choice replaces it,
     and later headers do not change it.
   - The client gates patch-level features on the negotiated version: a route
     added in `0.1.2` is used only when the negotiated version is `>= 0.1.2`.
   - When `/health` reports versions but none is compatible, the client stops
     as below. When it reports no version string at all, the client warns
     once, as for a response with no header, and goes on.
   - If any response other than `/health`, at startup or mid-session (for
     example after a server deploy), reports an incompatible `MAJOR.MINOR`,
     the client stops: it closes the stream, sends nothing more and reports
     `contract_mismatch`.
   - A compatible response with a higher patch is accepted silently. A
     response with no header, or with a header that is not a version string
     (§1.3), produces one warning, and the client goes on.
5. AG-UI `protocolVersion` is not sent.

---

## 2. Conventions

### 2.1 Encoding and casing

- All bodies are UTF-8 JSON without a BOM. Requests with a body use
  `Content-Type: application/json` (an optional `charset=utf-8` parameter is
  allowed). Responses are `application/json; charset=utf-8`, except the stream
  route (`text/event-stream; charset=utf-8`, §8.2).
- Routes use only `GET` and `POST`. `OPTIONS` is served only as a CORS
  preflight (§7.10); any other `OPTIONS` on a known path answers `405`, and on
  a path that is not known `404` (§7.0).
- Field names are **camelCase** (snake_case in the Python models). The one
  exception is the metadata key `"tack-kit"`.
- Event `type` values are **SCREAMING_SNAKE**, as in AG-UI. Enum values and
  error codes are **lowercase snake_case**. CUSTOM names are lowercase and
  dotted; card kinds are lowercase and may use dots (§2.3).

### 2.2 Absent, never null

- An optional field with no value is **left out**, never sent as `null`
  (AG-UI's producer rule, see [AG-UI versioning][ag-ui-versioning]).
- `null` appears only inside opaque JSON owned by the app: card `data`,
  `CUSTOM.value`, `args`, `pageContext`, `context`.

### 2.3 Identifiers and names

| Id or name                                                                                | Made by                | Format                                                                                                                                                                                                                      |
| ----------------------------------------------------------------------------------------- | ---------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `conversationId`, `turnId`, `messageId`, `toolCallId`, card id (= the card's `messageId`) | **server only** (§2.9) | Opaque, `^[A-Za-z0-9_-]{1,128}$`. UUIDv7 is recommended. Clients MUST NOT parse ids. Ids are never authorization tokens.                                                                                                    |
| `clientTurnId`                                                                            | client                 | `^[A-Za-z0-9_-]{1,100}$`. SHOULD be random (UUIDv4/v7 or ULID). Unique per conversation (§7.4).                                                                                                                             |
| `scope`                                                                                   | app                    | `^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$`, for example `help-panel`, `page:42`.                                                                                                                                                 |
| Card kind (`activityType`)                                                                | app                    | `^[a-z][a-z0-9_.-]{0,63}$`. The prefix `tack-kit.` is reserved.                                                                                                                                                             |
| Intent name, capability `id`                                                              | app                    | `^[a-z][a-z0-9_.-]{0,63}$`                                                                                                                                                                                                  |
| Card action `id`                                                                          | app                    | `^[a-z][a-z0-9_-]{0,31}$`, unique within a card.                                                                                                                                                                            |
| `CUSTOM` name                                                                             | app or contract        | `^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9_-]*)+$`, at most 128 characters, with at least one dot (a vendor or app prefix). Names without a prefix are reserved by AG-UI. The prefix `tack-kit.` is reserved for this contract. |
| Error `code`                                                                              | server or app          | `^[a-z][a-z0-9_]{0,63}$`                                                                                                                                                                                                    |

Text messages, tool results and cards share **one `messageId` space** per
conversation, because AG-UI treats an activity as a message. An id, once bound
to an item kind, stays bound to it. A server never mints the conversation id
`current`, because `/conversations/current` names a route (§7.0).

### 2.4 Time

- Every time value on the wire is an **integer number of milliseconds since
  the Unix epoch, UTC**: the event `timestamp` and every REST field whose name
  ends in `At`.
- The server takes **one clock reading per append**, inside the append
  transaction, and stamps every record of that append with the same
  `timestamp`: `max(previous timestamp, now)`, where the previous timestamp of
  a conversation whose log is empty is its `createdAt`. Timestamps therefore
  never decrease along `seq` and are never below `createdAt`. Two appends MAY
  share a timestamp, so a timestamp does not identify an append.
- All writers of a conversation read one clock: the database clock when the
  store has one, otherwise the clock of the one host that runs them all.
  `createdAt` is that clock's reading when the conversation is created.
- `lastActiveAt` is the `timestamp` of the acceptance append (§5.2) of the
  conversation's most recently accepted text, intent or card-answer turn, or
  `createdAt` while none has been accepted. A replay (§7.4) writes nothing of
  its own and does not change it.
- Leases and run durations are measured with that same clock. A run's
  duration starts at its `RUN_STARTED` timestamp, so a
  `RUN_ERROR turn_timeout` is stamped more than the run's `maxSeconds`
  (§4.1) after it. Readers do not check this.
- Times are informational. **Order comes from `seq` alone.** Clients MUST NOT
  compare event timestamps with the local clock for any logic, and clamp
  negative displayed durations to 0.
- Integers on the wire never exceed 2^53 − 1.
- An integer is a value, not a spelling. JSON does not tell `5` from `5.0` or
  `5e0`, and neither do JSON Schema's `integer` type and a JavaScript reader,
  so a field typed as an integer accepts every number whose value is whole. A
  writer writes the plain form `5`.
- The range holds inside app-owned JSON too (§2.2): every number whose value
  as a double is whole, such as `5`, `5.0`, `1e20` or `9007199254740993.5`
  (which a double holds as 9007199254740994), lies between −(2^53 − 1) and
  2^53 − 1. A JavaScript reader cannot hold a larger one exactly, so the two
  sides would see different values and different canonical JSON (§7.4). A
  request that breaks this answers `422 invalid_request`; a writer never emits
  one.

### 2.5 Strings and request parsing

- Request bodies MUST be parsed with a **depth-limited** parser. A parser
  depth or syntax error answers `422 invalid_request`, never `500`.
  `jsonMaxDepth` applies to the whole body. **Depth** counts objects and
  arrays, empty ones included: the outermost one is depth 1, and one nested
  directly in a container at depth n is at depth n + 1. Strings, numbers,
  `true`, `false` and `null` add nothing. A body exactly `jsonMaxDepth` deep
  passes this check; a deeper one answers `422 invalid_request`.
- U+0000 (NUL) is refused in every request string **and object key**,
  including those nested in opaque JSON: `422 invalid_request`. Unpaired
  UTF-16 surrogates are refused the same way.
- **Numbers are finite.** `NaN`, `Infinity` and `-Infinity` are not JSON, and
  a number that overflows a double, such as `1e400`, has no finite value. Both
  answer `422 invalid_request`; the server never keeps them as `null` or as
  infinity, which RFC 8785 cannot encode (§7.4).
- **Duplicate object keys** make a request invalid. A server SHOULD refuse them
  with `422`; a server that cannot detect them MUST use the last value (as
  `JSON.parse` does) and MUST NOT use the first.
- `bodyMaxBytes` is enforced **while the body is read**, including chunked
  transfer. `413 body_too_large` is sent before the whole body is buffered.
- Text lengths are counted in Unicode code points.
- A JSON size, such as `jsonMaxBytes`, is the number of UTF-8 bytes of the
  **parsed value** written as compact JSON: no whitespace outside strings;
  `"` and `\` escaped as `\"` and `\\`; U+0008, U+000C, U+000A, U+000D and
  U+0009 as their short escapes `\b`, `\f`, `\n`, `\r` and `\t`; every other
  character from U+0001 to U+001F as `\u00XX`; every other character written
  as itself, `/` included. How the request spelled the value does not count:
  `\u00e9` and `\/` in a request count as `é` and `/`. JSON writers spell
  some numbers differently (`5.0` or `5`, `1e-07` or `1e-7`), so the server's
  count decides.
- **Server output.** Before writing model-produced strings, the server strips
  NUL and replaces unpaired surrogates with U+FFFD. Long assistant text is
  split into deltas only on code-point boundaries.

### 2.6 Strict writers, tolerant readers

**The server as a writer is strict.** It validates its own output against the
closed models before appending. It never emits a field, event type or
`tack-kit.*` CUSTOM name this version does not define.

**The server as a reader of requests is strict.** An unknown body field,
unknown query parameter, repeated query parameter, wrong type, missing required
field or exceeded field limit (§2.7: text, JSON size, depth) answers
`422 invalid_request`. The `422` message MUST
NOT echo input values. This is why any new request field is a minor bump
(§1.4).

**The client as a reader of responses and events is tolerant.** It follows
AG-UI's [processing model][ag-ui-processing].

- `contract.schema.json` is closed. It is for producers and CI. **Readers MUST
  NOT use it to reject events or responses at runtime.**
- A reader decodes each record leniently into one of three results:
  - **event**: a known event, normalized (open-set values replaced by their
    fallback, unknown fields removed);
  - **unknown**: an event whose `type` the reader does not know;
  - **invalid**: a known event that fails the decoder checks below.
- **Decoder checks**, and only these: `seq` is an integer from 1 to
  2^53 − 1; `event` is an object with a string `type`; for a known type, every
  required field is present with the right JSON type (string, integer,
  boolean, object, array), recursively for nested known shapes; closed-set
  values are known; a `tack-kit.*` CUSTOM `value` matches its typed shape
  (§4.2). Readers do not check patterns and lengths. An optional field with
  the wrong JSON type is treated as absent; a nested shape that is present is
  checked like any other. `RunInfo.maxSeconds` is required of writers but
  read as optional (§4.1): a missing or non-integer value is absent, and the
  event stays valid.
- Timeline logic only ever sees decoded events. The generated TypeScript types
  describe what the writer sends; the decoder is the reader.

| Input                                                 | Client behaviour                                                                                                                                                                                                                                                                                          |
| ----------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Unknown field on a response, record or known event    | Ignore it.                                                                                                                                                                                                                                                                                                |
| Unknown `metadata` key                                | Keep it; AG-UI never strips metadata keys.                                                                                                                                                                                                                                                                |
| Unknown open-set value                                | Apply the fallback in §1.4.                                                                                                                                                                                                                                                                               |
| Unknown event `type`, unknown CUSTOM name             | As in §1.4.                                                                                                                                                                                                                                                                                               |
| Decoder result **invalid**                            | Skip the event, **advance the cursor**, report `invalid_event`. MUST NOT stop the stream (that would loop) and MUST NOT guess the event's meaning.                                                                                                                                                        |
| Record without a usable `seq`                         | Invalid, as above, but the cursor **stays** where it is: there is no `seq` to move it to. Report `invalid_event`; it is never a duplicate or a gap. On a stream, a record's `seq` is its frame's `id`; unlike other invalid records, a frame without a usable one also makes the reader reconnect (§8.3). |
| Structurally valid event that breaks a lifecycle rule | Apply the reader rules in §5.7.                                                                                                                                                                                                                                                                           |

### 2.7 Limits

The server enforces these limits and publishes its effective values in
`GET /health` under `limits` (§7.8). All values are integers. An
implementation MAY lower a limit that has a default; raising one above its
default is a contract change, except for the run durations below. A lowered
limit stays a positive integer and is published and enforced like its
default. When `eventsPageMax` or
`conversationsPageMax` is lowered below its route default (100 or 20), the
route default becomes that maximum.

The three per-caller limits (`activeTurnsMaxPerCaller`,
`conversationsCreatePerMinute`, `streamsMaxPerCaller`) are **off by default**.
The developer who deploys the server turns each one on and chooses its value;
until then the server does not enforce it and `limits` leaves its key out.
Each per-caller limit holds for the whole deployment, not for each process.

- `conversationsCreatePerMinute`: a conversation counts while less than
  60 000 ms have passed since its `createdAt`, across all scopes. Only a
  request that would create a conversation is refused, and a refused request
  does not count: `POST /conversations/current` that returns an existing
  conversation never answers `429` for this limit. The refusal's `Retry-After`
  is the number of seconds, rounded up, until the caller could create a
  conversation again.
- `streamsMaxPerCaller`: a stream counts from its `200` until the server
  closes it or sees its connection close, across all conversations.

**Run durations.** Every run has a duration in whole seconds, its
`maxSeconds` (§4.1). The server fixes it when it accepts the turn and writes
it in the turn's `RUN_STARTED`. A run still open past its deadline, its
`RUN_STARTED` timestamp plus its `maxSeconds`, is ended by recovery (§5.3
rule 11).

- `turnMaxSeconds` bounds every duration when the server fixes it. Its
  default is 7 200 s, and a server MAY raise it up to 86 400 s. A turn that
  waits in the queue keeps the duration it was accepted with, even when a
  restart lowers `turnMaxSeconds` before it starts.
- `turnDefaultSeconds` is the duration of a turn when neither its request nor
  the app names one. Its default is 600 s, or `turnMaxSeconds` when a server
  lowers that below 600 s, and a server MAY set it to any value up to
  `turnMaxSeconds`.
- `turnRequestMaxSeconds` is the longest duration a request may name
  (§7.3). It is **off by default**; the developer who deploys the server
  turns it on with a value up to `turnMaxSeconds`, and until then `limits`
  leaves its key out.
- The app MAY choose a duration from 1 s to `turnMaxSeconds` for a turn whose
  request names none, and MAY shorten one a request names, but never
  lengthens it. The duration written is the one the turn runs with.
- A server run (§5.1 rule 8) has the duration the app names for it, or
  `turnDefaultSeconds` when it names none. The archive run written while no
  run is open (§5.4 rule 13) always has `turnDefaultSeconds`.

| Limit                                                           | Default                                  | `limits` key                   | When exceeded                                                                                       |
| --------------------------------------------------------------- | ---------------------------------------- | ------------------------------ | --------------------------------------------------------------------------------------------------- |
| Request body                                                    | 65 536 bytes                             | `bodyMaxBytes`                 | `413 body_too_large`                                                                                |
| Turn `text`                                                     | 1–4 000 code points, not whitespace only | `textMaxChars`                 | `422 invalid_request`                                                                               |
| `pageContext`, `context`, `args` (each)                         | 16 384 bytes                             | `jsonMaxBytes`                 | `422 invalid_request`                                                                               |
| Nesting depth of a request body                                 | 32                                       | `jsonMaxDepth`                 | `422 invalid_request`                                                                               |
| Queued user turns per conversation                              | 5                                        | `queuedTurnsMax`               | `429 turn_queue_full`                                                                               |
| Running plus queued user turns per caller, across conversations | Off                                      | `activeTurnsMaxPerCaller`      | `429 rate_limited`                                                                                  |
| Conversations created per caller in any 60 seconds              | Off                                      | `conversationsCreatePerMinute` | `429 rate_limited` + `Retry-After`                                                                  |
| Open streams per caller                                         | Off                                      | `streamsMaxPerCaller`          | `429 rate_limited` on the stream route                                                              |
| Run duration, `RUN_STARTED` to terminal (`maxSeconds`)          | 7 200 s, at most 86 400 s                | `turnMaxSeconds`               | Recovery writes `RUN_ERROR turn_timeout`, or `turn_lost` if the lease expired first (§5.3 rule 11). |
| Run duration when neither request nor app names one             | 600 s                                    | `turnDefaultSeconds`           | –                                                                                                   |
| Run duration a request may name                                 | Off                                      | `turnRequestMaxSeconds`        | `422 invalid_request` (§7.3)                                                                        |
| Stream lifetime                                                 | 300 s                                    | `streamMaxSeconds`             | The server closes the stream (§8.5).                                                                |
| `limit` on `GET …/events` and `GET …/tail`                      | default 100, max 500                     | `eventsPageMax`                | Clamped.                                                                                            |
| `limit` on `GET /conversations`                                 | default 20, max 100                      | `conversationsPageMax`         | Clamped.                                                                                            |
| One serialized record                                           | 65 536 bytes                             | –                              | Server rule: long text is split into several deltas; an app `CUSTOM.value` is at most 16 384 bytes. |

**Whitespace** in "not whitespace only" means exactly these code points: U+0009
to U+000D, U+0020, U+0085, U+00A0, U+1680, U+2000 to U+200A, U+2028, U+2029,
U+202F, U+205F, U+3000 and U+FEFF (Unicode `White_Space` plus U+FEFF). Regex
engines disagree on `\s`, so the schema spells the set out.

Server-initiated turns (§5.1 rule 8) do not count toward `queuedTurnsMax` or
`activeTurnsMaxPerCaller`. A user turn never gets `429` because of server runs.
A user turn steered into a run (§5.2) counts toward `activeTurnsMaxPerCaller`
as a running turn until that run ends, even when the run is server-initiated.
It no longer counts toward `queuedTurnsMax`.

`queuedTurnsMax` counts the user turns that wait behind the open run. At 5,
five can wait and a sixth is refused. Queued intents and card answers count;
the open run does not. While the queue is paused (§5.1 rule 6), the first
waiting user turn does not count, since the turn accepted starts it.

### 2.8 Rendering and untrusted text

Assistant text comes from a model that reads untrusted input (`pageContext`,
tool output, web pages). Every wire string is therefore untrusted.

1. Every string on the wire is **plain text**, with one exception: assistant
   message text MAY be rendered as Markdown.
2. A Markdown renderer for assistant text MUST drop raw HTML; MUST allow only
   `http`, `https` and `mailto` link targets and add
   `rel="noopener noreferrer nofollow"`; and MUST NOT load remote images by
   default. A host MAY enable images for an allowlist of origins.
3. User text, tool labels (`toolCallName`), card action labels, card
   `summary`, card `data` values, capability `label` and `description`,
   conversation `title`, error `message` and every CUSTOM value are inserted
   **only as text nodes**, never through `innerHTML`,
   `dangerouslySetInnerHTML` or an equivalent.
4. Bidi override and isolate characters (U+202A–U+202E, U+2066–U+2069) are
   removed from labels and summaries before display.
5. CUSTOM values are never rendered as markup or executed.

### 2.9 Trust boundaries and authorization

1. **Caller claims.** `scope`, `context`, `pageContext` and `args` are
   assertions by the caller. The server MUST NOT use them as proof of
   authorization. A handler MUST re-check the caller's access to any object
   they name.
2. **Scope check.** The app provides a scope check that receives the
   authenticated caller, the `scope` and, when present, the `context`. It runs
   on conversation create, get-or-create, `GET /conversations/current`, list
   and `GET /capabilities`. A denial answers `404 scope_not_found`, the same
   answer as a scope that does not exist, so access to a scope cannot be
   probed. On `GET /conversations` without `scope`, a denial leaves that
   scope's conversations out instead (§7.2).
3. **Conversation visibility.** A conversation the caller cannot see fails
   the conversation lookup (§7.0 step 8), which answers
   `404 conversation_not_found`, never `403`.
4. **Nested resources.** `turnId` and `cardId` are looked up by the pair
   `(conversationId, id)` after the caller's access to the conversation is
   checked. An id from another conversation answers `404 turn_not_found` or
   `404 card_not_found` where the route's order of checks reaches that lookup
   (§7.0, §7.4); on an archived conversation, a card answer stops at
   `409 conversation_archived` first.
5. **Intents.** `POST …/intents` checks the intent against the
   conversation's `scope`. The intent is visible to the caller when a
   capability that `GET /capabilities` lists for this caller and that scope
   names it, or when the app accepts it without a capability in that scope.
   An intent that is not visible answers `422 intent_unknown`, so an intent
   the listing offers is never refused as unknown.
6. **Ids.** The server mints every wire id (`conversationId`, `turnId`,
   `messageId`, `toolCallId`, card id). It never takes an id from a handler's
   raw output, the model or the model provider.
7. **Reserved names.** The server refuses app CUSTOM names and card kinds that
   start with `tack-kit.`.
8. **Card actions.** Action ids and roles are set by the app's card-kind code,
   never by model output. A card kind MAY derive labels and `data` from model
   output; `data` is validated against the kind's schema before the snapshot
   is written.
9. **Prompts.** Servers SHOULD place `pageContext`, `args` and tool output in a
   delimited untrusted-data section of the model request, never in system
   instructions.
10. **Retention.** `pageContext` MUST be deleted when its turn reaches its
    terminal event or `turn_dequeued`. The server MUST NOT write request
    bodies, `text`, `pageContext` or `args` to access or error logs by
    default.

---

## 3. Event and record

**The event has no tack-kit envelope.** Each event is a pure AG-UI event. The
per-conversation `seq` travels **beside** the event, never inside it.

### 3.1 The event (AG-UI `BaseEvent`)

| Field       | Type         | Required                                                             | Notes                                                                                                                  |
| ----------- | ------------ | -------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `type`      | string (§4)  | yes                                                                  | The discriminator. Always the first key.                                                                               |
| `timestamp` | integer (ms) | yes in tack-kit                                                      | Optional in AG-UI; tack-kit always sends it.                                                                           |
| `metadata`  | object       | required on `RUN_STARTED`, optional on `RUN_ERROR`, absent elsewhere | tack-kit writes only under the key **`"tack-kit"`**. The key `"ag-ui"` is never written. Apps do not write `metadata`. |

Nothing else goes at the top level apart from the fields of each type in §4
(AG-UI events are closed). `rawEvent` and `subagentRunId` are not sent.

### 3.2 The record

```json
{
  "seq": 42,
  "event": {
    "type": "TEXT_MESSAGE_CONTENT",
    "timestamp": 1764000000123,
    "messageId": "m_9",
    "delta": "Hel"
  }
}
```

| Field   | Type        | Rule                                                                              |
| ------- | ----------- | --------------------------------------------------------------------------------- |
| `seq`   | integer ≥ 1 | Per conversation. Starts at 1, adds exactly 1 per record, no gaps, never changes. |
| `event` | `ChatEvent` | One event from §4.                                                                |

- **In SSE** the record is split into `id: <seq>` and `data: <event JSON>`
  (§8). The `data:` line is byte-identical to the record's `event`.
- **In the polling route, server storage and fixtures**, the record is the JSON
  object above.

**Ids that are not on each event:**

- `conversationId` comes from the URL and equals `threadId` on `RUN_STARTED`
  and `RUN_FINISHED`.
- `turnId` is the `runId` of the run open when the event appears. Every event
  lies inside exactly one run and runs never overlap, so a reader that applied
  the log from the start always knows it. Library notices about _another_ turn
  carry that turn's id in their `value`.
- `clientTurnId` is echoed only in `RunInfo` and in `tack-kit.turn_queued`.

---

## 4. Event types

tack-kit emits **11 AG-UI event types**. Fields are required unless marked `?`.
Every event also has `type` and `timestamp`.

| Type                   | Fields                                                                                                                                          | Emitted when                                                                                        |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| `RUN_STARTED`          | `threadId` (= conversationId), `runId` (= turnId), `metadata`: `{"tack-kit": RunInfo}`                                                          | A turn starts. First event of every turn.                                                           |
| `RUN_FINISHED`         | `threadId`, `runId`, `outcome`: `{type: "success"}` or `{type: "cancelled"}`, always sent                                                       | A turn ends normally or after a cancel.                                                             |
| `RUN_ERROR`            | `code` (required in tack-kit), `message` (safe to show users), `metadata?`: `{"tack-kit": {retryable: boolean}}`                                | A turn fails. Closes the open run. As in AG-UI, it carries no run id.                               |
| `TEXT_MESSAGE_START`   | `messageId`, `role`: `"user"` or `"assistant"`, always sent                                                                                     | User text is recorded, or the assistant starts a reply.                                             |
| `TEXT_MESSAGE_CONTENT` | `messageId`, `delta` (≥ 1 character)                                                                                                            | Text to append. A user message is exactly one delta with the full text.                             |
| `TEXT_MESSAGE_END`     | `messageId`                                                                                                                                     | The message is closed.                                                                              |
| `TOOL_CALL_START`      | `toolCallId`, `toolCallName`: **the human status label**, 1–120 code points, never the internal tool name; `parentMessageId?`                   | A tool that has a label starts. A tool without a label emits nothing.                               |
| `TOOL_CALL_END`        | `toolCallId`                                                                                                                                    | The tool finished, successfully or not.                                                             |
| `TOOL_CALL_RESULT`     | `messageId` (fresh), `toolCallId`, `content`: always `""`                                                                                       | Immediately after `TOOL_CALL_END`. Closes the call for generic AG-UI consumers and reveals nothing. |
| `ACTIVITY_SNAPSHOT`    | `messageId` (= card id), `activityType` (= card kind), `content`: `CardContent` (§6.2). `replace` is never sent (AG-UI default `true` applies). | A card opens, is answered or expires. Every change is a full snapshot.                              |
| `CUSTOM`               | `name` (§2.3), `value`: any JSON                                                                                                                | An app event, or a library notice (§4.2).                                                           |

### 4.1 `RunInfo`, in `RUN_STARTED.metadata["tack-kit"]`

```ts
type RunInfo =
  | { source: 'text'; clientTurnId: string; maxSeconds: number }
  | {
      source: 'intent';
      clientTurnId: string;
      intent: string;
      label?: string;
      maxSeconds: number;
    }
  | {
      source: 'card';
      clientTurnId: string;
      cardId: string;
      action: string;
      maxSeconds: number;
    }
  | { source: 'server'; maxSeconds: number };
```

- `maxSeconds` is the run's duration in whole seconds, from 1 to 86 400
  (§2.7). Every `RunInfo` a server writes carries it, including the archive
  run's, so each turn's duration stays in the log whatever the server's
  settings become later. A reader treats it as optional: when it is missing
  or not an integer, it is absent, and the event is still valid (§2.6).
- `clientTurnId` lets the tab that sent the turn match the run to its
  optimistic item, even when the stream delivers the run before the `POST`
  response.
- `intent` and `label` let the timeline draw a user-side chip. The server
  resolves `label` once, at acceptance, from the capabilities
  `GET /capabilities` lists for the caller and the conversation's scope
  (§7.7). It takes the label of the first capability, in list order, whose
  `intent` equals the request's and whose `args` equal the request's `args` as
  RFC 8785 canonical JSON (§7.4), an absent `args` counting as `{}`; otherwise
  the label of the first capability with the same `intent`; otherwise `label`
  is absent.
- The `info` of a queued turn's `tack-kit.turn_queued` equals the `RunInfo` of
  that turn's later `RUN_STARTED`.
- `cardId` and `action` tie a card turn to its answer.
- `source: "server"` marks a server-initiated run (§5.1 rule 8).
- `args` and `pageContext` are **never** written to the log.

### 4.2 Library CUSTOM names (`tack-kit.*`)

| `name`                           | `value`                                                                                                                                             | Emitted when                                                                                                                                                                                                                                                                                           |
| -------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `tack-kit.turn_queued`           | `TurnQueuedValue {turnId, info: RunInfo, text?}`. `text` is present exactly when `info.source = "text"` and holds the full typed text.              | A user turn is accepted while a run is open; written inside that open run in the acceptance append (§5.2). Not written for server-initiated turns.                                                                                                                                                     |
| `tack-kit.turn_dequeued`         | `TurnDequeuedValue {turnId, reason: "cancelled" \| "archived" \| "steered", messageId?}`. `messageId` is present exactly when `reason = "steered"`. | A queued turn is removed before it starts; written inside the open run, or, while the queue is paused, inside a server-initiated run of its own (§5.4). That turn never gets `RUN_STARTED`. With `steered`, the open run took the turn's text: `messageId` names the user message that follows (§5.2). |
| `tack-kit.turn_sent_now`         | `TurnSentNowValue {turnId}`                                                                                                                         | A send now (§7.5): the text turn `turnId` and every queued text turn before it go out now, together. Written inside the open run, as the first record of its append. The queued user turns keep their order.                                                                                           |
| `tack-kit.conversation_archived` | `ConversationArchivedValue {}`                                                                                                                      | The conversation is archived (§5.4 rule 13). Only the terminal event of its run follows it; nothing is appended after that.                                                                                                                                                                            |

- A library notice whose `value` fails its typed shape is decoded as
  **invalid** (§2.6).
- `contract.schema.json` describes a CUSTOM `value` as any JSON, so checking a
  record against it never reaches these value shapes. The models check them;
  `contract/fixtures/invalid/` covers the `turn_queued` rules (`text` present
  exactly for a text source; `info.source` never `"server"`).
- A `tack-kit.*` name this version does not define is refused by the models
  and by `contract.schema.json` alike. Readers still treat it as an unknown
  CUSTOM name (§1.4), because a later patch may add it.
- The enclosing run is only a container; `turnId` inside `value` names the
  turn the notice is about.
- App names use the app's own prefix, for example `acme.cart_updated`. Apps
  MUST NOT use `tack-kit.` (§2.9).
- CUSTOM events are stored and replayed. The client labels each record live or
  replayed (§8.6).

### 4.3 AG-UI types tack-kit does not emit

`TEXT_MESSAGE_CHUNK`, `TOOL_CALL_ARGS`, `TOOL_CALL_CHUNK`, `ACTIVITY_DELTA`,
`STATE_SNAPSHOT`, `STATE_DELTA`, `MESSAGES_SNAPSHOT`, `RAW`, `STEP_*`,
`REASONING_*`, `SUBAGENT_*`. Readers treat them as unknown types (§1.4).

---

## 5. Ordering and lifecycle

All rules are normative. The fixtures in `contract/fixtures/valid/` show them
in complete logs, and the tests check every valid log against the grammar
below and against each rule a log shows on its own (§10).

### 5.1 The log and runs

1. **Append-only.** Records are never changed or deleted. Removing data removes
   the **whole** conversation, which then answers `404 conversation_not_found`;
   partial log deletion is not allowed.
2. **Visible in order, read-your-writes.** A reader MUST NOT see record _n + 1_
   before record _n_.
   - `seq` is allocated and the records appended inside a transaction
     serialized per conversation (for example by locking the conversation
     row).
   - Streams and pages are served **by reading the log from the cursor**,
     never by relaying events held in memory.
   - Every read (`/events`, `/stream`, the `cursor_ahead` check, `lastSeq`)
     MUST see every committed append: read the primary, or wait for the
     replica to catch up.
3. **Atomic appends.** Records written together are committed together: an
   acceptance (§5.2); a terminal event plus the next turn's start (rule 6); a
   paused queue's start plus the request that starts it (rule 6); an
   expiry plus a new card (rule 20); a cancel or an archive, with any recovery
   it carries (rules 11–13); a send now, with the cancel, the start of the
   turns it sends and any recovery it carries (§7.5); a tool call's
   `TOOL_CALL_END` and
   `TOOL_CALL_RESULT` (rule 15); a steered turn's `turn_dequeued` and its user
   message (§5.2).
4. **Every event lies inside a run.** Nothing is written before the first
   `RUN_STARTED` or between two runs (see [AG-UI lifecycle
   events][ag-ui-lifecycle]).
5. **One open run per conversation.** Runs never nest or overlap; they follow
   one another.
6. **Queue.** A turn accepted while a run is open is **queued**, first in,
   first out, per conversation. When a run closes and the queue is not empty,
   the next turn's `RUN_STARTED` and its input records are written **in the
   same append** as the terminal event, unless the run closes by a cancel
   that pauses the queue (below). A run's handler may take the text turns at
   the head of the queue into its own run (§5.2). Turns sent now (§7.5) start
   together: the first of them starts, and the others join its run in the
   same append, ahead of every held server run.
   - **Paused queue.** A cancel of the running turn (rule 12) that leaves user
     turns waiting, none of them sent (§7.5), starts no turn: the queue is
     **paused**. Therefore _queue not empty ⇒ a run is open, or the queue is
     paused_.
   - A paused queue starts again only at a user's request, in one append that
     starts its first user turn, ahead of every held server run: an accepted
     user turn writes that start, then its own records as for a run that is
     open (§5.2); a send now starts the sent turns together (§7.5).
   - While the queue is paused, a cancel of a queued turn and an archive write
     their records in a server-initiated run of their own (rules 12, 13), and
     a server-initiated run the server starts is held (rule 8). When a cancel
     leaves no user turn waiting, the queue is no longer paused, and the next
     held server run starts in the same append.
   - A client SHOULD show that the queue is paused and how to start it again. A
     reader sees it as no open run while a turn's status is `queued`.
7. **Exactly one terminal event per started turn.** Every turn that started
   ends with exactly one `RUN_FINISHED` or `RUN_ERROR`; nothing of that turn is
   appended afterwards.
   - **Fencing:** an append that a turn's handler writes (its events or its
     own terminal event) succeeds only while that turn's run is the open run,
     its lease has not expired and its deadline has not passed (rule 11).
     Every other append (acceptance, cancel, archive, timeout, recovery, the
     start of a server-initiated run) needs no lease and is ordered by the
     per-conversation transaction of rule 2; one that writes a `RUN_STARTED`
     takes that run's lease as rule 11 says.
   - A turn removed from the queue (`turn_dequeued`) never started and has no
     terminal event.
8. **Server-initiated runs.** A server MAY start a run without a request, for
   example to deliver CUSTOM events from a background job.
   - It has `RunInfo {source: "server"}` and no input records, and is the only
     way to emit events outside a user turn.
   - While it waits it is **held**: it joins the same first in, first out
     queue as user turns at the moment the server requests it (rule 6), and
     survives a restart like a queued user turn (rule 10). No `turn_queued` is
     written for it, so the log shows its place only at its `RUN_STARTED`.
   - A held server run yields to user turns the client sends now (§7.5):
     they start ahead of every held server run.
   - Its handler MAY take queued text turns into the run, as any run's
     handler may (§5.2).
   - It does **not** count toward `queuedTurnsMax` or
     `activeTurnsMaxPerCaller`. The server bounds held server runs separately
     and refuses one beyond that bound with nothing written.
   - A server MAY give a server run a merge key, a value of its own that
     is never on the wire. A new request for the same job and key as a held
     server run joins that run: the held run keeps its place in the queue
     and takes the newer request's arguments and `maxSeconds`, and the
     merged request writes nothing. A request with no key never merges. A
     run that has started is never merged into, so a job and key pair has at
     most one running and one held run. A server that keeps a held run
     across a restart (rule 10) keeps its key with it.
   - It is refused, with nothing written, on an archived conversation, except
     the archive run itself (rule 13).
   - Clients cannot cancel it before it ends: `409 turn_not_cancellable`
     (rule 12). Archive still ends a running one with
     `RUN_FINISHED{cancelled}` (rule 13).
   - A server MAY withdraw a held server run by its job and merge key, for
     example when the work it was held for is cancelled. The run leaves the
     queue and never starts. It has no record, so the withdrawal writes
     nothing of its own. A run that has started is not held, so a withdrawal
     that finds no held run for the job and key withdraws nothing. A
     withdrawal is decided before the recovery that is due (rule 11).

**Grammar** (order only; overlap is governed by rules 14–22):

```
log             = run*                                   ; sequential, never nested
run             = RUN_STARTED input? item* end
input           = user_text                              ; text turn
                | answered_card                          ; card turn accepted while no run was open
item            = assistant_text | tool_call | card_snapshot | app_custom | queue_notice
                | steered_input
                | archived_notice                        ; archived_notice is always the last item of the log
queue_notice    = CUSTOM(tack-kit.turn_queued) answered_card?   ; one acceptance append (§5.2)
                | CUSTOM(tack-kit.turn_dequeued)         ; reason cancelled or archived
                | CUSTOM(tack-kit.turn_sent_now)         ; turns sent now (§7.5)
steered_input   = CUSTOM(tack-kit.turn_dequeued) user_text      ; reason steered (§5.2)
archived_notice = CUSTOM(tack-kit.conversation_archived)
user_text       = TEXT_MESSAGE_START(role=user) TEXT_MESSAGE_CONTENT TEXT_MESSAGE_END
assistant_text  = TEXT_MESSAGE_START(role=assistant) (TEXT_MESSAGE_CONTENT | queue_notice)* TEXT_MESSAGE_END
tool_call       = TOOL_CALL_START TOOL_CALL_END TOOL_CALL_RESULT
card_snapshot   = ACTIVITY_SNAPSHOT(state=open) | ACTIVITY_SNAPSHOT(state=expired)
answered_card   = ACTIVITY_SNAPSHOT(state=answered)
end             = RUN_FINISHED | RUN_ERROR               ; every item is closed before it (rule 17)
```

### 5.2 Acceptance

A turn is accepted in **one atomic append, committed before the route
answers**, so the `turnId` in the response is always in the log.

| Turn origin      | No run open: append =                              | A run is open: append =                            | When a queued turn starts (rule 6)           |
| ---------------- | -------------------------------------------------- | -------------------------------------------------- | -------------------------------------------- |
| Typed text       | `RUN_STARTED`, then `user_text`                    | `turn_queued{text}`                                | `RUN_STARTED`, then `user_text`              |
| Intent           | `RUN_STARTED` (RunInfo has `intent`, `label`)      | `turn_queued`                                      | `RUN_STARTED`                                |
| Card answer      | `RUN_STARTED`, then the card's `answered` snapshot | `turn_queued`, then the card's `answered` snapshot | `RUN_STARTED` (the card is already answered) |
| Server-initiated | `RUN_STARTED`                                      | nothing (held by the server)                       | `RUN_STARTED`                                |

- User text is written inside another turn's run only by steering (below). A
  queued text turn is visible through `turn_queued.text` until it starts or
  is steered.
- A card's `answered` snapshot is **always** written at acceptance, so every
  tab sees the answer at once and a second answer is checked against the log.
- While the queue is paused (§5.1 rule 6), the "No run open" column does not
  apply. For a user turn, the append starts the paused queue, then accepts the
  turn as for a run that is open. A server-initiated run is held.
- An acceptance append MAY land between an assistant message's `START` and
  `END` (grammar above). The server never delays acceptance to wait for a
  message boundary.

**Steering.** A run's handler MAY take queued text turns into its own run, so
that the reply it is writing answers them too. The server decides which
handlers do; nothing on the wire says so before it happens.

- The handler takes turns from the head of the queue, oldest first, and stops
  at the first turn that is not a text turn, so the queue keeps its order.
- It takes them only while no text message is open (rule 14).
- For each turn taken, the append writes, inside the open run,
  `turn_dequeued{turnId, reason: "steered", messageId}` and right after it
  that turn's `user_text`, whose `messageId` is the one the notice names.
  One append MAY take several turns, each notice followed by its message.
- The handler gets each turn it takes with its text and its `pageContext`
  (§7.4). The `pageContext` is then deleted, as for any dequeued turn (§2.9
  rule 10).
- A steered turn never gets `RUN_STARTED` and has no terminal event of its
  own. Its status is the status of the run it joined (§5.3, derived status).
  The run keeps its own deadline; the steered turn's `maxSeconds` is not
  used.
- The append is the handler's own, so fencing applies (rule 7).
- A run that starts for turns sent now (§7.5) takes the others the same way,
  in the append that starts it, right after its own `user_text`. Its
  handler gets them all when it starts, each with its text and
  `pageContext`.

### 5.3 Execution, leases and recovery

9. **Serial execution.** Only the turn whose run is open may append output,
   and its output appears only inside its own run (fencing, rule 7).
   - When a run ends by cancel, archive, timeout or recovery, the server stops
     that run's handler if it is still running. A worker whose append or
     heartbeat is fenced stops its handler too.
   - A worker starts no handler for a conversation while a handler it started
     for an earlier run of that conversation is still running.
   - A handler on another worker stops only once that worker learns its run
     ended. After a cancel, archive or timeout, a server SHOULD keep this
     under 1 s. Until then the old handler's effects outside the log can
     overlap the next turn's start; fencing keeps its output out of the log.
10. **Bounded life.** Every started turn reaches its terminal event:

    | How it ends                         | Terminal event                             |
    | ----------------------------------- | ------------------------------------------ |
    | Completes                           | `RUN_FINISHED{outcome:{type:"success"}}`   |
    | Cancelled (rule 12)                 | `RUN_FINISHED{outcome:{type:"cancelled"}}` |
    | Handler fails                       | `RUN_ERROR{code:"turn_failed"}`            |
    | Its deadline passes first (rule 11) | `RUN_ERROR{code:"turn_timeout"}`           |
    | Its lease expires first (rule 11)   | `RUN_ERROR{code:"turn_lost"}`              |

    Execution is **at most once**: a lost turn is never re-run automatically.
    Queued turns are durable; their `pageContext` is stored with the turn until
    it ends, so they survive a restart and run in order.

11. **Leases and recovery** (defaults are server settings, not published).
    - Execution holds a lease with a time-to-live (TTL), default **30 s**. The
      TTL is the same for every run, whatever its `maxSeconds`, so a run
      whose deadline comes before its lease's expiry ends with
      `turn_timeout` even when its worker died. Taking the
      lease, each heartbeat and each append of the run's handler set its
      expiry to that clock reading plus the TTL. A lease has expired when the
      clock reading is at or past its expiry, and an expired lease is never
      renewed.
    - A run's **deadline** is its `RUN_STARTED` timestamp plus its
      `maxSeconds` (§4.1); it has passed when the clock reading is past it
      (§2.4). From then on the handler's appends fail, as under an expired
      lease (rule 7).
    - Whoever writes a `RUN_STARTED` takes that run's lease and MUST dispatch
      its handler. If the lease lapses before the handler starts, the normal
      `turn_lost` path applies. The archive run written while no run is open
      (rule 13) and the run of a cancel while the queue is paused (rule 12)
      are the exceptions: their `RUN_STARTED` and terminal event share one
      append, so they have no handler and take no lease.
    - Recovery runs at least once per TTL, and on every request that touches
      the conversation: one that passes the conversation's lookup (§7.0
      step 8). Except for a cancel, a send now, an archive or a withdrawal
      (below), such a request writes the recovery that is due before it reads
      the log. The current and list routes (§7.2) look no conversation up by id, so they touch none
      and write no recovery: a `Conversation` they return shows the open run
      until a request that touches it writes recovery. When the open run's
      deadline has passed or its lease has expired, recovery writes in one
      append the closing records, `RUN_ERROR` and the next queued
      `RUN_STARTED`. The code names the first cause: `turn_timeout` when the
      deadline is earlier than the lease's expiry, `turn_lost` otherwise. A
      handler that keeps its lease but never ends therefore ends with
      `turn_timeout`. A cancel of the open run and an archive end that run as
      rules 12 and 13 say, whatever its deadline and lease.
    - **Cancel, send now, archive and withdrawal come first.** A cancel
      (rule 12), a send now (§7.5), an archive (rule 13) or a server's
      withdrawal of a held server run (rule 8)
      that arrives while recovery would end the open run is decided on the
      log as it stands. Its records come first in one append, and recovery
      writes in the same append only what is still due:
      - cancel of the open run ends it with `RUN_FINISHED{cancelled}`, and
        archive writes its form for an open run; that run gets no
        `RUN_ERROR`;
      - cancel of a queued turn writes its `turn_dequeued`, then recovery's
        closing records, `RUN_ERROR` and the next queued `RUN_STARTED`, if
        any; the cancelled turn never starts;
      - a refused cancel (`409 turn_not_cancellable`) writes nothing of its
        own; recovery writes as usual.
      - a withdrawal writes nothing of its own, then recovery's closing
        records, `RUN_ERROR` and the next queued `RUN_STARTED`, if any; the
        withdrawn run never starts.
      - a send now writes its `turn_sent_now`, if any, and its cancel of the
        open run, if it makes one; recovery then writes what is still due,
        and a run it starts belongs to the turns sent now (rule 6).
    - **A request that writes nothing of its own** still writes the recovery
      that is due, and its response reads the log after it: a read
      (`GET /conversations/{id}`, `/events`, `/stream`), a replay (§7.4), a
      cancel of an ended turn (rule 12) and a refused request. A cancel, a
      send now and a withdrawal are decided on the log before recovery
      (above), any other request on the log after it. A replay therefore
      answers `failed` for the turn whose run recovery ended, and `running` for the queued turn recovery started.
    - **Recovery comes before an acceptance.** When a new text turn, intent or
      card answer arrives while recovery would end the open run, recovery's
      records are written first, in their own append or at the start of the
      acceptance append, and the acceptance (§5.2) is decided on the log after
      them. The new turn's `status` (§7.4) and the queue's capacity
      (`429 turn_queue_full`) therefore count the queued turn that recovery
      started as running, not as waiting.
    - Worst case: a run ends within 2 × TTL of its worker's death, and within
      one TTL of its deadline.

**Derived status.** Each turn's status follows from the log alone; route
responses use the same five values:

| Status      | Condition                                                                           |
| ----------- | ----------------------------------------------------------------------------------- |
| `queued`    | Has `turn_queued`, and neither `RUN_STARTED` nor `turn_dequeued`                    |
| `running`   | Its run is open, or the run it was steered into is open                             |
| `succeeded` | `RUN_FINISHED{success}` (or an unknown outcome type)                                |
| `cancelled` | `RUN_FINISHED{cancelled}`, or `turn_dequeued` with reason `cancelled` or `archived` |
| `failed`    | `RUN_ERROR`                                                                         |

A steered turn (§5.2) has the status of the run inside which its
`turn_dequeued{steered}` was written: `running` while that run is open, then
that run's status.

### 5.4 Cancel and archive

12. **Cancel** (`POST …/turns/{turnId}/cancel`, §7.5). The cases are checked
    in this order, under the conversation's append lock:
    - **Ended turn** (status `succeeded`, `cancelled` or `failed`), whatever
      its source. The cancel writes nothing of its own; recovery that is due
      for the open run is still written, and the turn's final status is the
      one the log gave before it (rule 11). The route returns that status.
      Cancel is idempotent.
    - **Server-initiated turn that never started** (held, withdrawn, or
      dropped by an archive). It has no record (rule 8), so the cancel answers
      `404 turn_not_found`, as for an unknown id.
    - **Queued card-answer turn, or a running server-initiated turn.**
      Refused with `409 turn_not_cancellable`. An accepted answer is already
      `answered` in the log and cannot be revoked.
    - **Queued text or intent turn.** The route writes
      `turn_dequeued{reason:"cancelled"}` inside the open run. The turn never
      runs. While the queue is paused (rule 6), no run is open, so the append
      is a server-initiated run of its own: `RUN_STARTED{source:"server"}`, the
      notice and `RUN_FINISHED{success}`, then the next held server run's
      `RUN_STARTED` when no user turn waits any more.
    - **Steered turn** (§5.2) whose run is open. The cancel is a cancel of
      that run: refused with `409 turn_not_cancellable` when the run is
      server-initiated, otherwise as for a running turn below. The route
      returns the steered turn's status, which is then `cancelled`.
    - **Running turn.** The route writes one append, committed before it
      answers: the closing records of every open item (rule 17) and
      `RUN_FINISHED{cancelled}`. When user turns wait and none of them is sent
      (§7.5), nothing follows and the queue is paused (rule 6); otherwise the
      append ends with the next queued `RUN_STARTED`. This holds
      even when the turn's lease has lapsed or its deadline has passed: the
      cancel ends the run, and recovery writes no `RUN_ERROR` for it
      (rule 11). The server then stops the handler; fencing (rule 7) refuses
      anything the handler still appends. The server SHOULD tell the model on
      the next turn that the user cancelled.
    - **Race.** When cancel and completion race, the first terminal event
      appended wins.
    - **A disconnect never cancels.** Closing a stream, reloading or losing the
      network has no effect on any turn.
13. **Archive** writes, in one atomic append:
    - **If a run is open:** (1) `turn_dequeued{reason:"archived"}` for every
      queued turn, oldest first; (2) closing records for the running turn's
      open items; (3) `CUSTOM tack-kit.conversation_archived {}`;
      (4) `RUN_FINISHED{cancelled}`. The server stops the running turn's
      handler (rule 9). Held server runs are dropped without a notice.
    - **If no run is open:** `RUN_STARTED{source:"server"}`, while the queue
      is paused `turn_dequeued{reason:"archived"}` for every queued turn,
      oldest first, then `CUSTOM tack-kit.conversation_archived {}` and
      `RUN_FINISHED{success}`. Held server runs are dropped without a notice.
    - The conversation is then marked archived; nothing is appended afterwards.
      A second archive writes nothing.
    - A card answer dequeued by archive was never processed. Its card stays
      `answered`; the server MUST NOT pass that answer or its summary to a
      model.

### 5.5 Messages and tool calls

14. A text message is `START` → `CONTENT`\* → `END`, all with one `messageId`.
    Text messages never overlap one another.
15. A tool call is `TOOL_CALL_START` → `TOOL_CALL_END` →
    `TOOL_CALL_RESULT{content:""}`, all with one `toolCallId`; the result
    immediately follows the end.
16. Tool calls may overlap one another and an assistant message.
    `parentMessageId`, when present, names the assistant message open at the
    call's `TOOL_CALL_START`; a call MAY leave it out even while that message
    is open.
17. **Closing is mandatory.** Every message and tool call a run opened MUST be
    closed before its terminal event, whatever the terminal event is. The
    writer of the terminal append derives the open items from the log and
    writes their closing records in the same append, in this order:
    `TOOL_CALL_END` + `TOOL_CALL_RESULT` for each open tool call, in the `seq`
    order of their `TOOL_CALL_START`; then `TEXT_MESSAGE_END` for the open
    message.
18. A cancelled or failed assistant message stays in the log, closed and
    partial.

### 5.6 Cards and CUSTOM

19. A card opens with `ACTIVITY_SNAPSHOT{content.state:"open"}` inside a run.
20. **One open card per kind.** When a run opens a card of kind _K_ while
    another card of kind _K_ is open, the same append writes the old card's
    `expired` snapshot, then the new card's `open` snapshot. Only the newest
    card of a kind can be answered.
21. A card's snapshots, in `seq` order, are exactly one `open` and then at most
    one `answered` or `expired`. Nothing follows a final state. Every snapshot
    of a card has the `activityType` of its first one.
22. **Placement inside a message.** Between a text message's `START` and
    `END`, the log holds only that message's `CONTENT`, tool call records
    (rule 16), `tack-kit.turn_queued`, `tack-kit.turn_dequeued` (never a
    `steered` one: its user message would overlap the open one, rule 14),
    `tack-kit.turn_sent_now` and an acceptance's `answered` snapshot. App
    CUSTOM events and `open` or `expired` card snapshots are never written
    there, although AG-UI allows CUSTOM and activity events anywhere in an
    open run (see [AG-UI passthrough events][ag-ui-passthrough]).
23. **Producer enforcement.** The server checks at append time, and refuses
    with an internal error (never written):
    - an id it did not mint (§2.9);
    - a `messageId` already bound to another item kind;
    - a snapshot for a card in a final state, or a non-`open` first snapshot;
    - a snapshot whose `activityType` differs from its card's first snapshot;
    - an app CUSTOM event, or an `open` or `expired` card snapshot, while a
      text message is open (rule 22);
    - app CUSTOM names and card kinds with the `tack-kit.` prefix.

### 5.7 Reader rules

Readers apply these when a structurally valid event breaks a lifecycle rule.
They also cover readers that start partway through a log. Each case reports
`invalid_event`, except the first row (an event while no run is open) and the
two open-set cases listed after the table.

| Situation                                                                                      | Reader action                                                                                                                                   |
| ---------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| Event while no run is open                                                                     | Apply it with `turnId` undefined. The next `RUN_STARTED` closes any item it left open.                                                          |
| `RUN_STARTED` while a run is open                                                              | Close the previous run as `failed`, closing its open items; then apply.                                                                         |
| `RUN_FINISHED` / `RUN_ERROR` with no open run                                                  | Ignore it.                                                                                                                                      |
| Terminal event with items still open                                                           | Close them, as AG-UI does.                                                                                                                      |
| `TEXT_MESSAGE_CONTENT` / `END` for an unknown `messageId`                                      | Drop it.                                                                                                                                        |
| `TOOL_CALL_END` / `RESULT` without a `START`                                                   | Drop it.                                                                                                                                        |
| `answered` or `expired` snapshot for an unknown card                                           | Create the card item at this position in that state.                                                                                            |
| Snapshot after a final state                                                                   | Skip it.                                                                                                                                        |
| Snapshot whose `activityType` differs from the card's first snapshot                           | Skip it. The kind chooses the renderer and the shape of `data`, so it never changes.                                                            |
| A `messageId` reused for another item kind                                                     | Skip the event.                                                                                                                                 |
| `RUN_STARTED` for a turn that already started                                                  | Skip it.                                                                                                                                        |
| `RUN_STARTED` for a turn that `turn_dequeued` removed                                          | Apply it.                                                                                                                                       |
| `RUN_FINISHED` whose `runId` is not the open run                                               | Ignore it.                                                                                                                                      |
| `TEXT_MESSAGE_START` or `TOOL_CALL_START` for an id already started                            | Skip it.                                                                                                                                        |
| `TEXT_MESSAGE_CONTENT` / `END` for a closed message                                            | Drop it.                                                                                                                                        |
| `TOOL_CALL_END` for a closed call; `TOOL_CALL_RESULT` before the call's `END` or a second time | Drop it.                                                                                                                                        |
| A text message starts while another is open                                                    | Apply it; both stay open.                                                                                                                       |
| A second `open` snapshot for an open card                                                      | Update the card in place.                                                                                                                       |
| An app CUSTOM, or an `open` or `expired` card snapshot, between a message's `START` and `END`  | Apply it.                                                                                                                                       |
| `turn_queued` for a turn already known                                                         | Skip it.                                                                                                                                        |
| `turn_dequeued` for a turn that is not queued                                                  | Skip it.                                                                                                                                        |
| `turn_sent_now` for a turn that is not queued                                                  | Skip it.                                                                                                                                        |
| `turn_dequeued` `steered` while no run is open                                                 | Apply it as `cancelled`: the turn joined no run.                                                                                                |
| `turn_dequeued` `steered` not followed at once by the `TEXT_MESSAGE_START` it names            | Apply it. Only the record right after the notice can be the steered turn's message; a message that starts later belongs to the open run.        |
| `tack-kit.conversation_archived` while a message or tool call is open                          | Apply it. The run's terminal event closes the open items. With no run open, the notice closes them itself: no `RUN_STARTED` follows an archive. |
| A second `tack-kit.conversation_archived`                                                      | Skip it. The first one decides which run's terminal event is expected.                                                                          |
| An event after `tack-kit.conversation_archived`, other than its run's terminal event           | Apply it. An unknown `type` still goes to the app's event callback (§1.4).                                                                      |

A card snapshot in an unknown state is applied without a report wherever it
lands, unless another row of this table skips it: a snapshot after a final
state, or one whose `activityType` differs. As the first snapshot of an
unknown card, it creates the card item in that state. Card states are an open
set (§1.4), so a reader cannot tell whether a newer writer allows that state
there. For the same reason, a `tack-kit.*` name this version
does not define is applied without a report between a message's `START` and
`END`: a later patch may add a notice that is written there (§4.2).

### 5.8 Timeline ordering

A client builds its timeline from the log with these rules:

- Items appear in the order of their **first** record: messages, tool status
  lines, cards, intent chips, error lines.
- A card keeps the position of its first snapshot; later snapshots update it
  in place.
- An intent run draws a chip at its `RUN_STARTED` position. Server runs draw
  nothing of their own.
- A `RUN_ERROR` draws an error line at its position.
- **Pending turns** (status `queued`) are drawn **after** all items of the
  running turn, in queue order: a text turn as a pending user bubble (text
  from `turn_queued`), an intent turn as a pending chip. A card turn draws
  nothing extra (the card already shows the answer). When the turn's
  `RUN_STARTED` arrives, the pending item is replaced by the real one at its
  log position. `turn_dequeued` removes it. A `steered` one replaces it with
  the user message it names, at that message's position; that message item
  carries the steered turn's `turnId`.
- After `tack-kit.conversation_archived`, the timeline is read-only.
- The timeline does not try to tell truncated text from complete text. It
  exposes each item's `turnId` and each turn's status, so a UI can mark the
  last assistant message of a `cancelled` or `failed` turn.

### 5.9 Timeline model

The timeline is **not** part of the wire. A conforming client derives the
following model from a log.

```ts
type TimelineItem =
  | {
      kind: 'message';
      id: string;
      role: 'user' | 'assistant';
      text: string;
      state: 'streaming' | 'done';
      turnId?: string;
    }
  | {
      kind: 'tool';
      id: string;
      label: string;
      state: 'running' | 'done';
      turnId?: string;
    }
  | {
      kind: 'card';
      id: string;
      activityType: string;
      view: 'card' | 'summary' | 'hidden';
      content: CardContent;
      turnId?: string;
    }
  | { kind: 'intent'; turnId: string; intent: string; label?: string }
  | {
      kind: 'error';
      turnId?: string;
      code: string;
      message: string;
      retryable: boolean;
    }
  | {
      kind: 'pending';
      turnId: string;
      source: 'text' | 'intent';
      text?: string;
      intent?: string;
      label?: string;
    };

interface Timeline {
  items: TimelineItem[];
  turns: Record<string, TurnStatus>;
  openRunId?: string;
  archived: boolean;
  cursor: number;
}
```

### 5.10 Example log

```
seq  event
 1  RUN_STARTED {threadId:"c1", runId:"t1", metadata:{"tack-kit":{source:"text", clientTurnId:"k1"}}}
 2  TEXT_MESSAGE_START {messageId:"u1", role:"user"}
 3  TEXT_MESSAGE_CONTENT {messageId:"u1", delta:"Summarize this page"}
 4  TEXT_MESSAGE_END {messageId:"u1"}
 5  TOOL_CALL_START {toolCallId:"x1", toolCallName:"Reading the page…"}
 6  CUSTOM {name:"tack-kit.turn_queued", value:{turnId:"t2", info:{source:"text", clientTurnId:"k2"}, text:"And translate it"}}
 7  TOOL_CALL_END {toolCallId:"x1"}
 8  TOOL_CALL_RESULT {messageId:"r1", toolCallId:"x1", content:""}
 9  TEXT_MESSAGE_START {messageId:"a1", role:"assistant"}
10  TEXT_MESSAGE_CONTENT {messageId:"a1", delta:"The page lists…"}
11  TEXT_MESSAGE_END {messageId:"a1"}
12  ACTIVITY_SNAPSHOT {messageId:"card1", activityType:"confirm", content:{state:"open", actions:[{id:"no",label:"Not now",role:"dismiss"},{id:"yes",label:"Translate all",role:"primary"}], data:{pages:3}}}
13  RUN_FINISHED {threadId:"c1", runId:"t1", outcome:{type:"success"}}
14  RUN_STARTED {threadId:"c1", runId:"t2", metadata:{"tack-kit":{source:"text", clientTurnId:"k2"}}}
15  TEXT_MESSAGE_START {messageId:"u2", role:"user"}
16  TEXT_MESSAGE_CONTENT {messageId:"u2", delta:"And translate it"}
17  TEXT_MESSAGE_END {messageId:"u2"}
18  TEXT_MESSAGE_START {messageId:"a2", role:"assistant"}
19  CUSTOM {name:"tack-kit.turn_queued", value:{turnId:"t3", info:{source:"card", clientTurnId:"k3", cardId:"card1", action:"yes"}}}
20  ACTIVITY_SNAPSHOT {messageId:"card1", activityType:"confirm", content:{state:"answered", actions:[…same…], data:{pages:3}, action:"yes", summary:"Translate all pages."}}
21  TEXT_MESSAGE_CONTENT {messageId:"a2", delta:"Here is the translation…"}
22  TEXT_MESSAGE_END {messageId:"a2"}
23  RUN_FINISHED {threadId:"c1", runId:"t2", outcome:{type:"success"}}
24  RUN_STARTED {threadId:"c1", runId:"t3", metadata:{"tack-kit":{source:"card", clientTurnId:"k3", cardId:"card1", action:"yes"}}}
…
```

- Records 13–17 and 23–24 are each one append (rule 6). Records 19–20 are one
  acceptance append, written while message `a2` is open (rule 22).

---

## 6. Cards

A card is the server asking the user to choose. It is an AG-UI **activity**:
`messageId` is the card id, `activityType` the card kind, `content` a
`CardContent`. Cards are not AG-UI interrupts.

### 6.1 State machine

```
            answer accepted (written at acceptance, §5.2)
   open ───────────────────────────────────────────────► answered   (final)
     │
     └── a newer card of the same kind opens (rule 20) ─► expired    (final)
```

- An accepted answer is `answered` in the log at once. Cards do not expire on
  a timer.
- Archive writes no card snapshots. An archived conversation's cards stay as
  they are; answers are refused with `409 conversation_archived`.
- If the answer turn fails, is cancelled while running, or is dequeued by
  archive, the card stays `answered`. A refusal detected **at acceptance** (for
  example `invalid_args`) leaves the card `open`.

### 6.2 `CardContent`: a union tagged by `state`

| `state`      | Fields                                                                                 |
| ------------ | -------------------------------------------------------------------------------------- |
| `"open"`     | `actions: CardAction[]` (1–8), `data: object`                                          |
| `"answered"` | `actions`, `data`, `action` (the chosen action's `id`), `summary?` (1–500 code points) |
| `"expired"`  | `actions`, `data`                                                                      |

`CardAction = {id, label (1–80 code points), role: "primary" | "secondary" | "danger" | "dismiss"}`

- `state` is always the first key. `actions` and `data` are repeated unchanged
  in every snapshot, and the event's `activityType` stays the same (§5.6
  rule 21).
- `data` is specific to the card kind and opaque to the contract. A renderer is
  chosen by `activityType`; the app registers its renderers.
- `summary` is the server's one-line description of the outcome. It is fixed at
  acceptance by the card kind's synchronous summarizer (no model call) and is
  also the model's record of the user's choice.
- **Rules only the models check.** JSON Schema cannot express these, so the
  models' validators enforce them and `contract/fixtures/invalid/` covers each:
  action ids are unique within a card; `action` names one of `actions`.
- The schema itself rejects a card with more than one `dismiss` action and a
  card kind that starts with `tack-kit.`.

### 6.3 Action roles

| Role        | Meaning                                                 | Suggested look and order (not part of the contract)           |
| ----------- | ------------------------------------------------------- | ------------------------------------------------------------- |
| `primary`   | The main positive choice                                | Filled; last                                                  |
| `danger`    | Goes forward but destroys something or cannot be undone | Filled, danger colour; last. The UI MAY ask for confirmation. |
| `secondary` | Another valid choice                                    | Outlined; middle                                              |
| `dismiss`   | Decline or close without acting                         | Text button; first. Its answer hides the summary line (§6.5). |

Suggested order: **dismiss → secondary → primary/danger**; within a group the
server's order is kept. The role carries the meaning; look and order are UI
defaults a host can override. An unknown role is drawn as `secondary`.

### 6.4 Answering

`POST /conversations/{id}/cards/{cardId}/answer` with
`{clientTurnId, action, args?, pageContext?}` (§7.4).

- The server accepts only listed action ids and validates `args` for the card
  kind as untrusted input.
- The answer turn's handler receives the **stored** snapshot (kind, `data`,
  `actions`), never ids or data sent by the client.
- An answer starts a new turn, queued like any other. A card never holds a run
  open.

### 6.5 What the timeline shows

A card's view is a pure function of its latest `content`:

| Card state                                                           | View                                                                                   |
| -------------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| `open`                                                               | `card` (the kind's renderer, or the fallback renderer, or nothing for an unknown kind) |
| `answered`, `summary` present, chosen action's role is not `dismiss` | `summary`: one plain-text line, also for unknown kinds                                 |
| `answered`, chosen action's role is `dismiss`                        | `hidden`. The summary stays on the wire and with the model.                            |
| `answered` without `summary`                                         | `hidden`                                                                               |
| `expired`, or an unknown state                                       | `hidden`                                                                               |

- Every `answered` snapshot carries both `action` and `actions`, so the result
  needs only that one event and holds across replays.
- While the tab's own answer request is in flight, the card shows its buttons
  disabled with progress on the chosen one. This is client state.

---

## 7. Routes

### 7.0 Common rules

- Paths are relative to a **base URL the app provides**; any account or version
  segment belongs to it.
- Requests carry `Authorization: Bearer <token>`, checked by an app-provided
  authenticator. Cookie authentication is allowed (§7.10). Tokens MUST NOT be
  accepted in query strings.
- Every non-2xx response has the error body of §9, except a response to
  `HEAD`, which has no body.
- **POST bodies.** The `Content-Type` of every `POST` MUST be the media type
  `application/json`, parsed as in RFC 9110 §8.3.1: the type, the subtype and
  parameter names compare case-insensitively, and the only parameter allowed
  is `charset` with the value `utf-8` in any case, quoted or not. A missing
  `Content-Type`, one given more than once, another media type or another
  parameter, and an empty body (zero bytes) answer
  `415 unsupported_media_type` **before any state change**. A non-empty body
  that is not one JSON value in UTF-8 (a byte order mark, invalid UTF-8, only
  whitespace, a syntax error) answers `422 invalid_request` (§2.5). Routes
  with no input (archive, cancel) take exactly `{}`. A `GET` ignores any body
  and its `Content-Type`.
- **Methods and paths.** A known path is a route path of this section, with
  any one non-empty segment in place of `{id}`, `{turnId}` or `{cardId}`. Ids
  are checked against their pattern later (Parameters below). A literal
  segment wins over `{id}`: `/conversations/current` is only the path of the
  two current routes, while `/conversations/current/events` is the events
  path of a conversation `current`, which does not exist. A path that is
  not known, including one with a trailing slash, answers `404 not_found` for
  every method and is never redirected. On a known path, a method the path
  does not serve, `HEAD` included, answers `405 method_not_allowed` with an
  `Allow` header that lists the path's methods in the order `GET, POST`.
  `OPTIONS` is a CORS preflight when §7.10
  makes it one; any other `OPTIONS` answers `405` like any other method.
- **Common errors.** Every route MAY also return `400 contract_unsupported`
  (not `/health`), `401 unauthorized` (not `/health`), `403 forbidden`,
  `422 invalid_request` (query parameters, and `Last-Event-ID` on
  `GET …/stream`, step 6),
  `429 rate_limited`, `500 internal` and `503 unavailable`. Every `POST` MAY
  also return `413 body_too_large`, `415 unsupported_media_type` and
  `422 invalid_request` for its body. Route tables list only route-specific
  codes, and also name `429 rate_limited` on the routes where a per-caller
  limit of §2.7 can answer it.

**Order of checks.** The server checks a request in this order and answers
the first failure:

1. Route: `404 not_found`, or `405 method_not_allowed`. A CORS preflight
   (§7.10) is answered at this step and goes no further.
2. `Tack-Kit-Contract` (not on `/health`): `400 contract_unsupported`.
3. Readiness: `503 unavailable` while the server starts or shuts down.
4. Authentication (not on `/health`): `401 unauthorized`; then the route's
   authorization: `403 forbidden`.
5. Path ids, from left to right: an id that does not match its pattern
   answers its resource's `404` (table below).
6. Query parameters, and `Last-Event-ID` on `GET …/stream`:
   `422 invalid_request`.
7. A `POST` body: `Content-Type` and an empty body (`415`), then size while
   the body is read (`413`), then parsing and validation (`422`).
8. On the routes that take `scope`, the scope check: `404 scope_not_found`.
   Then the conversation, looked up by id and caller:
   `404 conversation_not_found`.
9. The route's own checks: on the turn routes, the replay check, then the
   state checks, such as intent visibility (§2.9) and, for a new card answer,
   the order of §7.4; on `/events` and `/stream`, `409 cursor_ahead`. A
   per-caller `429 rate_limited` comes last.

`500 internal`, and `503 unavailable` for an outage, can answer at any step. A
malformed `cardId` therefore answers `404 card_not_found` even on an archived
conversation, while a well-formed unknown one answers
`409 conversation_archived` (§7.4). A proxy in front of the server may answer
earlier; a client acts on the code it gets, never on this order.

**Parameters:**

| Name                | In     | Format                                | Required                                                                                             | Default       | Invalid value                                                                |
| ------------------- | ------ | ------------------------------------- | ---------------------------------------------------------------------------------------------------- | ------------- | ---------------------------------------------------------------------------- |
| `id` (conversation) | path   | Id pattern                            | yes                                                                                                  | –             | `404 conversation_not_found`                                                 |
| `turnId`            | path   | Id pattern                            | yes                                                                                                  | –             | `404 turn_not_found`                                                         |
| `cardId`            | path   | Id pattern                            | yes                                                                                                  | –             | `404 card_not_found`                                                         |
| `scope`             | query  | Scope pattern                         | yes on `GET /conversations/current` and `GET /capabilities`; no on `GET /conversations` (all scopes) | –             | `422 invalid_request`                                                        |
| `archived`          | query  | `true` or `false`                     | no                                                                                                   | `false`       | `422`                                                                        |
| `limit`             | query  | `^[1-9][0-9]{0,3}$`                   | no                                                                                                   | route default | `422`; above the maximum is clamped                                          |
| `cursor`            | query  | opaque, ≤ 512 characters              | no                                                                                                   | –             | unreadable, or from a request with other `scope` or `archived` (§7.2): `422` |
| `after`             | query  | `^(0\|[1-9][0-9]{0,15})$`, ≤ 2^53 − 1 | no                                                                                                   | `0`           | `422`                                                                        |
| `before`            | query  | `^[1-9][0-9]{0,15}$`, ≤ 2^53 − 1      | no                                                                                                   | no bound      | `422`                                                                        |
| `turns`             | query  | `^[1-9][0-9]{0,15}$`, ≤ 2^53 − 1      | no                                                                                                   | `20`          | `422`                                                                        |
| `Last-Event-ID`     | header | same as `after`                       | no                                                                                                   | –             | `422`                                                                        |

A query string is read as `application/x-www-form-urlencoded`. It is split on
`&`, and empty parts are skipped. Each part is split on its first `=`; a part
without `=` has the empty value. Names and values are then percent-decoded as
UTF-8, with `+` read as a space, and only then checked against the names,
patterns and lengths above. So `scope=page%3A42` is the scope `page:42`, and
`after=1&%61fter=2` repeats `after`. A value that is empty, contains NUL
(§2.5) or is not valid UTF-8 after decoding answers `422 invalid_request`,
never `500`. A parameter the route does not take is unknown, so `scope` on
`POST /conversations/current`, which reads its scope from the body, answers
`422`.

Unknown or repeated query parameters answer `422 invalid_request`.

Only `GET …/stream` reads `Last-Event-ID` (§8.4). Every other route ignores
the header, whatever its value. The server reads `Tack-Kit-Contract` and
`Last-Event-ID` without the spaces and tabs at either end of the value. Either
header sent on more than one line is malformed, even when the lines are equal.
A malformed `Tack-Kit-Contract` answers as §1.5 says
(`400 contract_unsupported`, except on `GET /health`). A malformed
`Last-Event-ID` answers `422 invalid_request` on `GET …/stream`.

### 7.1 Shapes

```ts
Conversation   = { id, scope, title?: string (1–200), context?: object,
                   archived: boolean, lastSeq: integer ≥ 0,
                   openRunSeq?: integer ≥ 1, createdAt: ms, lastActiveAt: ms }
TurnStatus     = "queued" | "running" | "succeeded" | "cancelled" | "failed"
TurnAccepted   = { turnId, status: TurnStatus, created: boolean }
CancelResult   = { turnId, status: TurnStatus }
SendNowResult  = { turnId, status: TurnStatus }
EventRecord    = { seq, event: ChatEvent }
EventsPage     = { events: EventRecord[], hasMore: boolean, lastSeq: integer, archived: boolean }
TailPage       = { from: integer ≥ 1, events: EventRecord[], hasMore: boolean, lastSeq: integer, archived: boolean }
Capability     = { id, label (1–80), intent, args?: object, description?: string (≤ 200), icon?: string (≤ 64) }
ErrorBody      = { code, message, retryable?: boolean }
```

- `title` is set by the server or app; clients cannot set it.
- `context` is opaque, fixed for the conversation's life, handed to handlers
  and never written to events. It is a caller claim (§2.9).
- `lastSeq` is 0 for an empty log. `openRunSeq` is the `seq` of the open run's
  `RUN_STARTED`, absent when no run is open; so `openRunSeq ≤ lastSeq`.
- A `Conversation`, an `EventsPage` or a `TailPage` is built from one read of the
  conversation, so its fields agree: when `archived` is true, `lastSeq` is the
  `seq` of the log's last record, the archive's `RUN_FINISHED` (§5.4 rule 13).
- **`lastActiveAt` is user activity** (§2.4): assistant output,
  server-initiated runs and the start of a queued turn do not change it. So
  `lastActiveAt ≥ createdAt`.
- **Rules only the models check.** JSON Schema cannot compare two fields, so
  the schema accepts a `Conversation` that breaks `openRunSeq ≤ lastSeq` or
  `lastActiveAt ≥ createdAt`; the models' validators reject it.
- `icon` is an opaque icon name the UI maps through its own registry; an
  unknown name shows no icon.

### 7.2 Conversations

| Method and path                                      | Request                                | Success                                               | Route errors                                        |
| ---------------------------------------------------- | -------------------------------------- | ----------------------------------------------------- | --------------------------------------------------- |
| `POST /conversations/current`                        | `CreateConversation {scope, context?}` | `200 Conversation` if one exists; `201` if created    | `404 scope_not_found`, `429 rate_limited`           |
| `GET /conversations/current?scope=`                  | –                                      | `200 Conversation`                                    | `404 conversation_not_found`, `404 scope_not_found` |
| `POST /conversations`                                | `CreateConversation`                   | `201 Conversation`, always new ("New chat")           | `404 scope_not_found`, `429 rate_limited`           |
| `GET /conversations?scope=&archived=&limit=&cursor=` | –                                      | `200 ConversationList {conversations, nextCursor?}`   | `404 scope_not_found`                               |
| `GET /conversations/{id}`                            | –                                      | `200 Conversation`                                    | `404 conversation_not_found`                        |
| `POST /conversations/{id}/archive`                   | `{}`                                   | `200 Conversation` with `archived: true`. Idempotent. | `404 conversation_not_found`                        |

- **Current** is the caller's non-archived conversation in `scope` with the
  greatest `lastActiveAt`, ties broken by the greatest `id`. Ids are compared
  byte by byte. Nothing else decides it. A conversation created by "New chat"
  is current until the user acts in another one, unless another conversation
  in the scope is ahead of it in this order. One can be ahead if it has the
  same `lastActiveAt` and a greater `id`, or if the server clock stepped back.
- `POST /conversations/current` is an **atomic get-or-create**; two tabs
  opening at once share one conversation. `context` is used only when a
  conversation is created.
- `POST /conversations` does not archive the previous conversation.
- **List** holds only the caller's conversations, ordered by `lastActiveAt`
  descending, then by `id` descending (byte by byte). `archived=true` lists
  only archived conversations. Without `scope`, the scope check (§2.9) runs
  once for each scope the caller has conversations in, without `context`. The
  conversations of a denied scope are left out, and the route does not answer
  `404 scope_not_found`. A page may hold fewer than `limit` conversations.
  Only an absent `nextCursor` means no more pages.
- **The list is live.** A page continues after the last conversation of the
  page before it, in the order above. A conversation that becomes active while
  a client pages moves above the cursor, so later pages do not hold it,
  whether or not an earlier page did.
- A `cursor` is valid only with the `scope` and `archived` values of the
  request that returned it. A cursor the server cannot read, or one sent with
  other values, answers `422 invalid_request`.
- **Archive** follows rule 13. Archived conversations stay readable through
  `/events` and `/stream`.

### 7.3 Typed turns

`POST /conversations/{id}/turns` with
`SubmitTurn {clientTurnId, text, maxSeconds?, pageContext?}`.

Returns `202 TurnAccepted` (created) or `200 TurnAccepted` (replay, §7.4).
Route errors: `404 conversation_not_found`, `409 conversation_archived`,
`409 idempotency_conflict`, `429 turn_queue_full`, `429 rate_limited`.

**Duration.** `maxSeconds`, on all three turn routes, names the turn's
duration in whole seconds (§2.7). It is part of schema validation: while
`turnRequestMaxSeconds` is off, a body that has `maxSeconds` answers
`422 invalid_request`, and while it is on, so does a value below 1 or above
`turnRequestMaxSeconds`. The app MAY shorten the duration (§2.7); the turn's
`RUN_STARTED`, and its `turn_queued` when it waits, carry the duration it
runs with.

### 7.4 Intents, card answers and idempotency

| Method and path                                  | Body                                                                    | Additional errors                                                                                            |
| ------------------------------------------------ | ----------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| `POST /conversations/{id}/intents`               | `SubmitIntent {clientTurnId, intent, args?, maxSeconds?, pageContext?}` | `422 intent_unknown`, `422 invalid_args`                                                                     |
| `POST /conversations/{id}/cards/{cardId}/answer` | `AnswerCard {clientTurnId, action, args?, maxSeconds?, pageContext?}`   | `404 card_not_found`, `409 card_answered`, `409 card_expired`, `422 card_action_unknown`, `422 invalid_args` |

Both return `202` or `200 TurnAccepted` and share the errors of §7.3.

**Idempotency** (all three turn routes):

- `clientTurnId` is unique per conversation across the three routes, enforced
  by a unique key on `(conversationId, clientTurnId)` and kept for the
  conversation's lifetime.
- **Replay.** A known `clientTurnId` returns `200` with that turn's `turnId`,
  its current `status` and `created: false`. A replay writes nothing of its
  own. Recovery that is due is still written first, and `status` is read on
  the log after it (§5.3 rule 11).
- **Meaning fields.** A replay must use the same route and the same meaning
  fields: `text` (typed turn); `intent`, `args` (intent); `cardId`, `action`,
  `args` (answer); and `maxSeconds` on all three, where an absent
  `maxSeconds` differs from every number. Otherwise
  `409 idempotency_conflict`. `pageContext` is not compared.
- **Comparison.** Meaning fields are compared as the
  [RFC 8785](https://www.rfc-editor.org/rfc/rfc8785) (JCS) canonical JSON of
  the parsed values. Key order is ignored, an absent `args` counts as `{}`,
  and `true` differs from `1`. `text` is compared code point for code point,
  without normalization. The server stores a hash of the canonical form with
  the turn.
- **Order of checks.** The replay check runs after authentication,
  conversation lookup and schema validation, and before every state check. It
  is **repeated under the append lock** inside the acceptance transaction, so
  two concurrent identical requests produce one turn: the loser takes the
  replay path (200 or 409), never a second turn and never a `5xx`. The state
  checks that can change while the request waits also run under that lock,
  `409 conversation_archived` first, so no acceptance is appended after an
  archive (§5.4 rule 13).
- **Client duty.** The client creates `clientTurnId` once per user action and
  reuses it for every retry of that action. It repeats a turn, intent or answer
  `POST` only after a network error, after a `408` or `5xx` unless the error
  is not retryable (§9.1), or once after a `401` with a refreshed token
  (§9.2). It does not repeat one after a `429`: there `retryable` means the
  user may try again later, which is a new action with a new `clientTurnId`.

**Order of checks for a new card answer:** (1) archived →
`409 conversation_archived`; (2) card exists in this conversation →
`404 card_not_found`; (3) card is `open` → `409 card_answered` /
`409 card_expired`; (4) `action` is listed → `422 card_action_unknown`;
(5) `args` valid for the kind → `422 invalid_args`; (6) capacity →
`429 turn_queue_full` / `429 rate_limited`. Steps 3–6 and the acceptance append
run under the conversation's append lock, and step 1 is repeated there first,
so an archive that commits after step 1 still answers
`409 conversation_archived`.

- `pageContext` is an object of at most `jsonMaxBytes`, passed to the turn's
  handler, never logged or echoed, and deleted when the turn ends or is
  dequeued.
- `args` is untrusted and validated per intent and per card kind.
- For a new turn (`created: true`), `status` in `TurnAccepted` is the status
  its acceptance append (§5.2) gives it: `running` when the append starts its
  run, `queued` when it writes `turn_queued`. This holds even when the turn
  has moved on before the response is sent. The log is the source of truth.

### 7.5 Cancel and send now

`POST /conversations/{id}/turns/{turnId}/cancel` with `{}`.

- Returns `200 CancelResult {turnId, status}`, the turn's status after the
  request. A queued text or intent turn, or a running turn that is not
  server-initiated, reads `cancelled`, because the cancel is in the log before
  the response.
- Idempotent: an ended turn returns its final status unchanged, whatever its
  source (rule 12).
- Route errors: `404 conversation_not_found`, `404 turn_not_found`,
  `409 turn_not_cancellable` (a queued card answer, a running
  server-initiated turn, or a turn steered into one). A server-initiated turn
  that never started has no record, so its id is not found (rule 12).

`POST /conversations/{id}/turns/{turnId}/send-now` with `{}` asks that this
queued text turn and every queued text turn before it go out now, together.
The turns after it are not sent: they keep waiting, unless a steering
handler takes them too (§5.2). The queued user turns keep their order;
the sent turns start ahead of every held server run (§5.1 rule 6). A client
offers send now on the last of the text turns at the head of the queue.

- Returns `200 SendNowResult {turnId, status}`, the turn's status after the
  request, recovery included: `queued` while the turn still waits, `running`
  once it started or joined a run.
- It is decided on the log as it stands, like a cancel; recovery that is
  still due follows in the same append (rule 11).
- Only a text turn with no queued intent or card answer ahead of it can be
  sent now. Any other queued turn is refused with
  `409 turn_not_sendable`, and nothing is written. Held server runs ahead of
  it do not count: they have no record (§5.1 rule 8) and wait behind the
  turns sent now.
- While the queue is paused (§5.1 rule 6), the sent turns start together at
  once, ahead of every held server run, and no notice is written.
- Otherwise the request writes `tack-kit.turn_sent_now{turnId}` inside the
  open run, as the first record of its append (§4.2). The turns it names are **sent**
  until they start, join a run or are dequeued. Then:
  - **The open run's handler steers, and no held server run waits among the
    sent turns.** The server asks that handler to take them as soon as it can,
    for example by stopping the reply it is writing. The handler takes them
    in its own append (§5.2); how its reply answers them is up to the app.
  - **Otherwise, when the open run is not server-initiated,** the request
    cancels it as rule 12 says for a running turn, and the sent turns start
    together in the same append.
  - **Otherwise** (a server-initiated run whose handler cannot take them
    now),
    nothing more is written. A client can show that the turns wait for a run
    whose `source` is `server`.
- **Together** means one append that writes the first sent turn's
  `RUN_STARTED` and `user_text`, then for each other sent turn, in queue
  order, `turn_dequeued{steered}` and its `user_text` (§5.2). However the
  open run ends, the run that follows is the sent turns' (§5.1 rule 6).
- A send now of a turn that is already sent writes nothing; when the open
  run's handler steers, the server asks it again. A client that repeats the
  request after a lost response therefore never cancels a run.
- A turn that is running, steered or ended: nothing of its own is written,
  and the route returns its status. For such a turn, send now is idempotent.
- Route errors: `404 conversation_not_found`, `404 turn_not_found`,
  `409 turn_not_sendable`. A server-initiated turn that never started has
  no record (§5.1 rule 8), so its id is not found.

### 7.6 Events (polling) and stream

| Method and path                                        | Success                      | Route errors                                                         |
| ------------------------------------------------------ | ---------------------------- | -------------------------------------------------------------------- |
| `GET /conversations/{id}/events?after=&before=&limit=` | `200 EventsPage`             | `404 conversation_not_found`, `409 cursor_ahead`                     |
| `GET /conversations/{id}/tail?turns=&before=&limit=`   | `200 TailPage`               | `404 conversation_not_found`                                         |
| `GET /conversations/{id}/stream?after=`                | `200 text/event-stream` (§8) | `404 conversation_not_found`, `409 cursor_ahead`, `429 rate_limited` |

- `events` holds the records with `seq > after`, and `seq < before` when
  `before` is given, ascending, at most `limit`. `lastSeq` and `archived` come
  from the same read (§7.1). `hasMore` is true when a record the page would
  hold follows the last returned one; an empty page has `hasMore: false`.
- **Clean start.** A `RUN_STARTED` is a clean start when, in the log before
  it, no card is open and no turn that `turn_queued` announced waits other
  than the one it starts. No run, text message or tool call is open at any run
  start (§5.1 rule 5, §5.5 rule 17); held server runs have no record and do
  not count. A reader that starts with an empty timeline at a clean start
  draws, from that record on, the same items as a reader of the whole log
  (§5.8), so the log can be read in pieces that each begin at a clean start.
  An open card therefore keeps every later run start from being clean until it
  is answered or expired.
- **`/tail`** finds the `turns`-th last `RUN_STARTED` with `seq < before`
  (`before` defaults to `lastSeq + 1`) and returns as `from` the latest clean
  start at or before it. `from` is 1 when fewer than `turns` runs started
  below `before`. `events` holds the records with `from ≤ seq < before`,
  ascending, at most `limit`; `hasMore` is true when more of them follow the
  last returned one, and the client reads them with
  `GET …/events?after=<last seq>&before=<before>`. A `before` above
  `lastSeq + 1` reads as `lastSeq + 1`. The route never answers
  `409 cursor_ahead`.
- **A cursor above `lastSeq`** (the `after` value on `/events`, the cursor of
  §8.4 on `/stream`) means the client holds a log the server does not have
  (for example after a restore). Before answering `409 cursor_ahead`, the
  server SHOULD wait up to 2 s for `lastSeq` to reach the cursor.

### 7.7 Capabilities

`GET /capabilities?scope=` returns
`200 CapabilityList {capabilities: Capability[]}`. Route error:
`404 scope_not_found`.

- The list is already filtered for the caller and is shown in array order.
- When the user picks an item, the client posts its `intent` and `args` to
  `POST …/intents` exactly as listed. The server still validates them (§2.9).

### 7.8 Health

`GET /health` (no authentication) returns:

```ts
200 Health = { status: "ok", contract: "0.2.0", contracts?: string[], server?: { name, version }, limits: Limits }
Limits = { bodyMaxBytes, textMaxChars, jsonMaxBytes, jsonMaxDepth, queuedTurnsMax, activeTurnsMaxPerCaller?,
           conversationsCreatePerMinute?, streamsMaxPerCaller?, eventsPageMax, conversationsPageMax,
           turnMaxSeconds, turnDefaultSeconds, turnRequestMaxSeconds?, streamMaxSeconds }
```

- `server` is **absent by default**; a server sends it only when its operator
  turns it on.
- `activeTurnsMaxPerCaller`, `conversationsCreatePerMinute`,
  `streamsMaxPerCaller` and `turnRequestMaxSeconds` are present only when
  that limit is on (§2.7). A client that offers a duration field SHOULD show
  it only while `turnRequestMaxSeconds` is present.
- A client reads `limits` like any response (§2.6), and also requires each
  value to be a positive integer. When a required key is missing or unusable,
  it ignores `limits` and uses the defaults of §2.7. An optional key with an
  unusable value is read as absent. Whatever `limits` says, a client never
  sends a page `limit` outside 1 to the maximum of §2.7.
- The host can mount `/health` outside the authenticated base path; clients
  default to `<baseUrl>/health`.
- It takes no query parameters: any parameter answers `422 invalid_request`
  (§2.6).
- When it is not healthy, the server answers `503 unavailable` (§9.2) with the
  error body.

### 7.9 Response headers

- Every response: `Tack-Kit-Contract: <version>`.
- `429` and `503` carry `Retry-After` when the server knows a value. Servers
  send delta-seconds; clients accept delta-seconds and HTTP-date.

### 7.10 CORS and cross-site requests

- Methods `GET`, `POST`. Allowed request headers: `Authorization`,
  `Content-Type`, `Last-Event-ID`, `Tack-Kit-Contract`. Exposed response
  headers: `Tack-Kit-Contract`, `Retry-After`.
- **Preflight.** `OPTIONS` on a known path (§7.0) is a preflight when CORS is
  on, `Origin` is an allowed origin and `Access-Control-Request-Method` names
  a method the path serves. A browser sends a preflight without credentials,
  so it is answered before the version check and authentication: `204` with
  no body, `Access-Control-Allow-Origin` set to that origin,
  `Access-Control-Allow-Methods` and `Access-Control-Allow-Headers` with the
  lists above, comma-separated in that order, `Vary: Origin`,
  `Tack-Kit-Contract` with the server's default version (§1.5),
  `Access-Control-Max-Age` when the server sets one, and
  `Access-Control-Allow-Credentials: true` when it allows credentials. Any
  other `OPTIONS` on a known path answers `405` (§7.0) without
  `Access-Control-Allow-Origin`.
- Origins come from an **explicit allowlist**. A server never sends
  `Access-Control-Allow-Origin: *` together with credentials and never
  reflects an arbitrary `Origin`. It sends `Vary: Origin`, and SHOULD send
  `Access-Control-Max-Age` (for example 600).
- **Cookie authentication**, when used cross-origin, needs
  `Access-Control-Allow-Credentials: true` and a specific allowed origin. A
  cookie authenticator MUST also verify `Origin` (or `Sec-Fetch-Site`) on every
  `POST`, and SHOULD require `SameSite=Lax` or `Strict` cookies.
- The JSON-only rule for `POST` (§7.0) makes every cross-origin `POST`
  preflighted.

---

## 8. Streaming

### 8.1 Request

```http
GET /conversations/{id}/stream?after=41
Authorization: Bearer …
Accept: text/event-stream
Tack-Kit-Contract: 0.2.0
```

`Last-Event-ID` is optional. A client that sends `Authorization`, as this one
does, sends `after` and leaves `Last-Event-ID` out (§8.4).

### 8.2 Response

```http
HTTP/1.1 200 OK
Content-Type: text/event-stream; charset=utf-8
Cache-Control: no-cache, no-transform
X-Accel-Buffering: no
Tack-Kit-Contract: 0.2.0
```

- The `200` response MUST carry `Content-Type: text/event-stream; charset=utf-8`
  and `Cache-Control: no-cache, no-transform`, and SHOULD carry
  `X-Accel-Buffering: no`. It is never compressed: it has no
  `Content-Encoding` header. The server ignores the request's `Accept` header.
- Errors found **before** the stream opens are normal JSON error responses.
- Once open, the server never writes an error frame. A turn's failure is a
  `RUN_ERROR` record.

### 8.3 Frames

```
retry: 3000

id: 41
data: {"type":"RUN_STARTED","timestamp":1764000000000,"threadId":"c1","runId":"t9","metadata":{"tack-kit":{"source":"text","clientTurnId":"k9","maxSeconds":600}}}

: keepalive

```

- Each record is one frame: `id: <seq>`, one `data:` line with the compact
  event JSON, and a blank line. No `event:` line. Lines end with LF. Each frame
  is flushed at once.
- These are exactly AG-UI's `data:` frames; AG-UI consumers ignore `id:`,
  `retry:` and comments (see the [AG-UI HTTP SSE transport][ag-ui-http-sse]).
- The server MAY send one `retry: <ms>` line first.
- Readers MUST accept CR, LF and CRLF, `data:` split over several lines, and
  fields in any order (WHATWG rules).
- **Frames that are not records.** A reader takes a frame's `seq` from the
  `id:` line of that frame alone, never from an earlier frame.
  - A frame whose `event:` line names anything but `message` is not a record.
    Readers ignore it. An empty `event:` value means `message` (WHATWG), so a
    frame with `event:` and nothing after it is read like a frame with no
    `event:` line.
  - A frame with no `id:` line, or with an id that is not a `seq`
    (`^[1-9][0-9]{0,15}$`, at most 2^53 − 1), is a protocol error. The reader
    drops the frame, reports `invalid_event`, leaves the cursor in place and
    reconnects from the cursor with the backoff of §8.7, as after a network
    error. Every record in the log has a `seq`, so the id was lost on the way
    and the reconnect asks for the record again. If the same frame comes back,
    the backoff spaces the attempts, so the reader never loops without a
    pause. An `id:` line that contains NUL is ignored (WHATWG).
  - A frame with a line, or with data, longer than 262 144 characters is a
    protocol error too, and the reader treats it like a frame without a usable
    id. That is four times the largest record (§2.7), so only a fault on the
    way produces one. The reader does not wait for the end of such a line.
  - A frame with a usable id whose `data` is not JSON is an invalid record
    (§2.6). The reader takes it through §8.6 like any other record: it is
    skipped, and the cursor advances to its id.

### 8.4 Resume cursor

- The cursor is the **larger** of `after` and `Last-Event-ID` when both are
  present; whichever is present otherwise; `0` when neither is. Each value
  names a `seq` the client already applied, so the larger one is always safe,
  and a native `EventSource` that reconnects to `?after=0` with
  `Last-Event-ID: 812` resumes at 812.
- The server sends every record with `seq > cursor` in order, then stays open
  and sends live records.
- A client that can set headers SHOULD use `fetch` (so it can send the Bearer
  header), always send `after`, and never send `Last-Event-ID`.
- **AG-UI adapters** resume from `0`, or from `openRunSeq − 1` (§7.1), so the
  stream they relay starts at a `RUN_STARTED`.

### 8.5 Keepalive, close and re-authorization

- After 15 s with nothing written, the server writes `: keepalive`.
- The server MUST close a stream no later than `streamMaxSeconds` after it
  opened and no later than the expiry of the credential that opened it, when
  the authenticator reports one. Authorization is re-evaluated on every
  connect. The server MAY also close at any frame boundary (deploys,
  restarts).
- A close is not an error and says nothing about any turn. The stream covers
  every turn of the conversation.
- On an archived conversation the server sends every record with
  `seq > cursor` and then closes the stream right after the record whose `seq`
  is `lastSeq`, the terminal event of the archive run (§5.4 rule 13), instead
  of staying open (§8.4). A stream that is open when the archive is written
  closes the same way.
- A stream opened on an archived conversation with `cursor = lastSeq` is
  answered with `200` and the headers of §8.2. Its body holds nothing but the
  optional `retry:` line of §8.3, and the stream closes at once.

### 8.6 Client receive algorithm

Applied to every record, from the stream or from polling:

```text
cursor = seq of the last applied record (0 at start)

on record r:
  if r has no usable seq:        skip + invalid_event (§2.6); cursor unchanged;
                                 on a stream, reconnect from the cursor (§8.3)
  elif r.seq <= cursor:          drop (duplicate)
  elif r.seq == cursor + 1:      decode and apply (or skip + invalid_event, §2.6); cursor = r.seq
  else:                          # gap
    buffer stream frames that arrive meanwhile
    repeat: page = GET /events?after=cursor&limit=eventsPageMax; apply each record in order
            until cursor >= r.seq - 1 or not page.hasMore
    if cursor < r.seq - 1:       close the stream, discard the buffer, reconnect from cursor
    else:                        handle r, then the buffer, in seq order, with this same algorithm
```

A client never applies a record over a gap. A usable `seq` is an integer from
1 to 2^53 − 1 (§2.6); a record without one, such as `seq: 0`, is reported, not
dropped as a duplicate, and it never moves the cursor.

**Live and replayed records.**

- The client captures the **replay boundary once per client instance, before
  its first attach**, from `Conversation.lastSeq`, from an `/events` page or
  from a `TailPage`. It does not change it on reconnect.
- A record with `seq ≤` boundary is **replayed**; a later one is **live**. The
  app's event callback receives the flag, so an app side effect does not run
  again on reload.
- After a `cursor_ahead` reset, the client discards its timeline. It then
  either fetches `GET /conversations/{id}`, takes its `lastSeq` as the new
  boundary and reattaches with `after=0`, or reads the tail again as below and
  takes the boundary from the `TailPage`.

**Starting from the tail.** A client MAY skip the start of a long log. It
reads `GET …/tail`, applies the records from `from` with an empty timeline and
its cursor at `from − 1`, reads the rest of the page with `/events` while
`hasMore` is true, and then attaches from its cursor. To show earlier records,
it reads `GET …/tail?before=<from>` into a second, empty timeline and joins
the two: the items of both in order, without the earlier piece's pending
items; `turns` from both, the later one winning; `openRunId`, `archived` and
the cursor from the later one. The earlier piece ends at a clean start, so its
pending items are the only thing the later piece replaces.

### 8.7 Reconnect policy

| Situation                                                                                  | Client action                                                                                                                                                                                                                                                                              |
| ------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Network error, server close, 40 s without bytes, `5xx`, `408`                              | Reconnect from the cursor after 1 s, 3 s, then every 10 s, each with ±20 % jitter. Reset to 1 s after a frame with a usable `seq` arrives (§8.3). A `Retry-After` on the response makes the wait at least that long (§7.9).                                                                |
| `429`                                                                                      | Wait for `Retry-After` (or 10 s), but at least 1 s, then reconnect.                                                                                                                                                                                                                        |
| `401`                                                                                      | Refresh the token and retry once; if it fails again, stop and report.                                                                                                                                                                                                                      |
| `409 cursor_ahead`                                                                         | Reset as in §8.6, and reattach at once the first time. After every later reset, wait as for a network error.                                                                                                                                                                               |     |
| Applied `tack-kit.conversation_archived`                                                   | Keep reading: the terminal event of its run follows it (§5.4 rule 13). When the stream ends or breaks, open no new stream. Read `GET …/events` from the cursor as a polling client does (§8.8), which **stops** once `EventsPage.archived` is true and it has caught up. **Not an error.** |
| `Conversation.archived` (or `EventsPage.archived`) is true and the cursor equals `lastSeq` | Do not open a stream.                                                                                                                                                                                                                                                                      |
| Any other `4xx`, an error body with `retryable: false`, or a contract mismatch             | Stop and report. Permanent.                                                                                                                                                                                                                                                                |

- The `401` and `409 cursor_ahead` rows apply whatever the error body's
  `retryable` says. On any other error, a body with `retryable: false` stops
  the client, even on a `5xx`, `408` or `429`.
- Every request a client waits on while it follows the log is given up after
  40 s without an answer and handled as a network error: reading the
  conversation or its tail, opening the stream, and each `GET …/events` page, including
  the pages of a gap fill.
- A client that the app closes passes no further record, state change or
  error to the app. Turn, intent and answer requests it already sent still
  finish, and their result goes to the caller that sent them.

### 8.8 Polling equivalence

- `GET …/events` returns the same records, in the same order, as the stream;
  each `event` is byte-identical to the stream's `data:` line and each `seq`
  equals its `id:`.
- A client may switch between the two at any `seq`. A polling client applies
  §8.6 and loops while `hasMore` is true; suggested intervals are 1–2 s while a
  turn is running or queued, 15–30 s when idle; it stops when
  `EventsPage.archived` is true and it has caught up.

---

## 9. Errors

### 9.1 Shape

```json
{
  "code": "card_answered",
  "message": "This card was already answered.",
  "retryable": false
}
```

- `code` is stable and meant for machines. The set is **open**.
- `message` is English by default and **safe to show users**; the server can
  localize it. It never contains exception text, stack traces, internal names
  or echoed input values.
- `retryable` is optional; when absent, the default from the tables applies.
  For an HTTP error the default is also true whenever the status is `408`,
  `429` or `5xx`, so a code §9.2 does not list follows its status. A
  retryable `429` on a turn, intent or answer `POST` is left to the user; the
  client does not repeat that request (§7.4).
- `RUN_ERROR` uses the same `code`/`message` pair; its `retryable` travels as
  `metadata["tack-kit"].retryable`.

### 9.2 HTTP error codes

| Code                     | Status | Default `retryable`                      | When                                                                                              |
| ------------------------ | ------ | ---------------------------------------- | ------------------------------------------------------------------------------------------------- |
| `contract_unsupported`   | 400    | false                                    | Malformed or incompatible `Tack-Kit-Contract` request header                                      |
| `unauthorized`           | 401    | false (retry once after a token refresh) | Missing, invalid or expired credentials                                                           |
| `forbidden`              | 403    | false                                    | Authenticated, but the route is not allowed. Never used to hide a conversation or scope.          |
| `not_found`              | 404    | false                                    | Unknown route                                                                                     |
| `scope_not_found`        | 404    | false                                    | The scope check denied the scope, or it does not exist                                            |
| `conversation_not_found` | 404    | false                                    | Unknown conversation, or one the caller cannot see                                                |
| `turn_not_found`         | 404    | false                                    | Turn not in this conversation                                                                     |
| `card_not_found`         | 404    | false                                    | Card not in this conversation                                                                     |
| `method_not_allowed`     | 405    | false                                    | Unsupported method on a known path; `Allow` is sent                                               |
| `conversation_archived`  | 409    | false                                    | Turn, intent or answer on an archived conversation                                                |
| `idempotency_conflict`   | 409    | false                                    | `clientTurnId` reused with different meaning fields                                               |
| `card_answered`          | 409    | false                                    | The card was already answered                                                                     |
| `card_expired`           | 409    | false                                    | A newer card of the same kind replaced it                                                         |
| `turn_not_cancellable`   | 409    | false                                    | Cancel of a queued card answer, of a running server-initiated turn, or of a turn steered into one |
| `turn_not_sendable`      | 409    | false                                    | Send now of a queued intent or card answer, or of a text turn behind one (§7.5)                   |
| `cursor_ahead`           | 409    | false (reset, then reload)               | The request's cursor (§7.6) > `lastSeq`                                                           |
| `body_too_large`         | 413    | false                                    | Body over `bodyMaxBytes`                                                                          |
| `unsupported_media_type` | 415    | false                                    | `POST` with a missing, repeated or other `Content-Type`, or with an empty body (§7.0)             |
| `invalid_request`        | 422    | false                                    | Body that is not JSON, schema failure, unknown field or parameter, NUL, depth, limit exceeded     |
| `card_action_unknown`    | 422    | false                                    | The action id is not on the card                                                                  |
| `intent_unknown`         | 422    | false                                    | Intent not visible to the caller in the conversation's scope (§2.9)                               |
| `invalid_args`           | 422    | false                                    | `args` refused by the intent's or card kind's validation                                          |
| `turn_queue_full`        | 429    | true                                     | The conversation already has `queuedTurnsMax` queued user turns, counted as §2.7 says             |
| `rate_limited`           | 429    | true                                     | A per-caller limit that is on (§2.7), or an app or deployment limit; may carry `Retry-After`      |
| `internal`               | 500    | true                                     | Unexpected failure. Message: "Something went wrong."                                              |
| `unavailable`            | 503    | true                                     | Not healthy, shutting down or overloaded                                                          |

### 9.3 `RUN_ERROR` codes

| Code                       | Default `retryable`                 | Meaning                                                                                 |
| -------------------------- | ----------------------------------- | --------------------------------------------------------------------------------------- |
| `turn_failed`              | true                                | The handler or the model failed. Generic default.                                       |
| `turn_lost`                | true                                | The worker died: recovery found its lease expired first (rule 11).                      |
| `turn_timeout`             | true                                | The turn outlived its `maxSeconds`: recovery found its deadline passed first (rule 11). |
| app codes (any other code) | set by the app; `false` when absent | Open set; the client shows `message`.                                                   |

`turn_failed`, `turn_lost` and `turn_timeout` belong to the library. A server
writes them only for the endings §5.3 gives them, always with
`metadata["tack-kit"].retryable: true`, and never passes one of them through
as an app's code. When `RUN_ERROR` carries no `retryable`, a reader uses the
default above.

A retry is always a **new** turn with a new `clientTurnId`. The server never
re-runs a turn by itself.

### 9.4 Client-only codes (not on the wire)

| Code                | Meaning                                                                                                                                                                                                                                                 |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `network`           | No usable response: a network error, a body that is not JSON, or an error response without an error body. `status` is 0, except for an error response without an error body, which keeps its HTTP status so that the client acts on that status (§8.7). |
| `contract_mismatch` | The server's contract version is incompatible                                                                                                                                                                                                           |
| `invalid_event`     | A record was skipped, a lifecycle rule was broken or a stream frame was dropped (§2.6, §5.7, §8.3)                                                                                                                                                      |

---

## 10. Conformance

Golden fixtures live in `contract/fixtures/`. `python -m
tack_kit.contract.fixtures` records them from the models; `pnpm
contract:generate` runs it and `pnpm contract:check` fails when a committed
fixture differs from its output. [`contract/fixtures/README.md`](fixtures/README.md)
lists every fixture and the rule it shows.

- **`valid/<name>.records.jsonl`**: one conversation log per file, one
  `EventRecord` per line in compact JSON, in `seq` order from 1. Ids and
  timestamps are deterministic. Records written in one append share a
  timestamp (§2.4), and each append is stamped later than the one before. The
  clamp allows equal timestamps, but these fixtures never use them, so the
  tests can tell appends apart. The logs assume the default limits of §2.7.
  A log whose recovery depends on the lease TTL (§5.3 rule 11), which is not
  a limit, names the TTL it is read with in its description. Each log is
  validated against `contract.schema.json` and the vendored AG-UI schema, and
  checked as one whole AG-UI stream. The Python tests check that every record
  parses with the models and re-serializes byte for byte, validates against
  `#/$defs/EventRecord`, and that its event validates against the AG-UI
  schema; they also walk each log in `seq` order and check the grammar, the
  `turn_timeout` stamp of §2.4, the `retryable` of the library's `RUN_ERROR`
  codes (§9.3) and what a log shows of rules 3–8, 11, 13–17 and 19–22 of §5.
  The TypeScript tests validate every record against `#/$defs/EventRecord`
  with Ajv.
- **`invalid/<name>.json`**: `{description, rejectedBySchema, record}`. The
  models MUST reject every `record`. When `rejectedBySchema` is true,
  `contract.schema.json` rejects it too. When it is false, the record breaks
  only a rule the schema does not carry (§6.2, §4.2), so the schema accepts
  it; both test suites check the schema verdict in both directions.
- **`valid/<name>.timeline.json`**: the timeline of §5.9 that a reader holds
  after chosen records of the log `<name>`, as `checkpoints` of
  `{afterSeq, timeline}`; the last one is the end of the log. A reader applies
  every valid log without skipping or reporting a record, and matches every
  checkpoint.
- **`tolerance/<name>.json`**: raw `steps`, some broken, that a reader applies
  in order. Each step states the record's `result` (`applied`, `skipped`,
  `duplicate`, `gap`, `invalid` or `unknown`), whether it reports
  `invalid_event` (`reported`) and whether the app's event callback receives
  the event (`app`); `timeline` is the end state. They pin the rules of §2.6,
  §5.7 and §8.6. The models reject every record a step marks `invalid` or `unknown`.
- **`stream/<name>.json`**: the text of an SSE response as `chunks`, split
  where a network might split them, and the `frames` a reader finds in them,
  in order. Each frame gives its `data`, its `id` when the frame has one (an
  `id:` line that contains NUL is ignored), and `seq`: the record's `seq`, or
  `null` when the frame is a protocol error (§8.3). Frames a reader ignores are
  not listed. They pin the framing rules of §8.3.
- **`http/<name>.json`**: the exchanges of a server with clients, as
  `{description, rules, settings?, app?, ids, clock, seed, steps}`. They pin
  the rules of §1.5, §2, §4.1, §7, §8.2, §8.4, §8.5 and §9 that a log cannot
  show, and the server's side of §5 (queue, cancel, archive, recovery) at the
  HTTP boundary.
  - `settings` holds the server settings the file changes: changed or
    per-caller `limits`, as `/health` publishes them (§2.7), the lease TTL
    `leaseTtlMs` (§5.3 rule 11, not published) and the CORS allowlist (§7.10).
  - `app` describes what the app provides: the caller each bearer token
    authenticates, the scopes the scope check denies, each intent with the
    scopes where it needs no capability and, optionally, its `maxSeconds`
    (the duration the app gives the intent's turns, §2.7), the capabilities
    per scope and caller, the card kinds, the title and whether the server is
    healthy. An intent's `maxSeconds` is the duration of its turns when the
    request names none, and it shortens a longer one the request names.
  - A server mints its own ids (§2.9), and a fixture cannot know them, so
    `ids` lists the ids the fixture writes for them, in the order they first
    appear: exchange by exchange, in the appended records and then in the
    response body. A replay compares ids up to that renaming: the server's
    ids, in the order they first appear, stand for the entries of `ids` in
    order, and a later request that names an entry sends the server's id for
    it. Every id but a conversation id is renamed within its conversation,
    where it is looked up (§2.9 rule 4), so it may also name a seeded record
    of another conversation. An id minted for a request that writes and
    returns nothing never appears, so it takes no entry. Since a minted id is
    known only by its order, an expected current conversation or list never
    breaks a `lastActiveAt` tie (§7.2) between a minted conversation and
    another one.
  - `clock` is where the scripted clock starts, in ms.
  - `seed` holds the conversations that exist before the first step, each
    with its committed log: a `valid/` log or a list of records. An open run
    in a seeded log has no live handler, and its lease expired before the
    first step and before the run's deadline.
  - A step moves the clock forward, sets what each handler dispatched from
    then on does, or holds one `exchange`. An `idle` handler blocks until its
    run ends and keeps its lease: when the clock moves, the replay heartbeats
    for it often enough that its lease never expires. A `dead` handler never
    writes or heartbeats, so its lease expires one TTL after the clock reading
    at which its `RUN_STARTED` was written. A `finish` handler ends its run
    with `RUN_FINISHED{success}` at once. A `steer` handler blocks and keeps
    its lease like an `idle` one; when a send now asks it to (§7.5), it takes
    the queued text turns at once, in one append (§5.2).
  - An exchange is a `request`, the expected `response` and the records the
    exchange `appended`, which may be none. The request gives the method, the
    raw path and query, the headers, sent exactly as listed, and at most one
    body: `body` as JSON, `bodyText` as UTF-8 text or `bodyBase64` as bytes,
    since some requests are malformed on purpose. The response gives the
    status, the headers it must carry with their values, the headers it must
    not carry, and either the exact `body`, an `error` code (an error body of
    §9 with any safe `message`), the `bodyText` of a stream, read until the
    server closes it, or none of them for a response that has no body (a
    `HEAD` response, a `204` preflight), which the server sends without one.
    A `bodyText` holds frames only: a stream matches it once its optional
    leading `retry:` line (§8.3) and its comment lines (§8.5) are removed.
  - `appended` holds every append committed from the time the request is sent
    until the server is idle: the response is complete and every `finish`
    handler dispatched by then has returned and its records are committed.
    The next step starts only then. Each append is a non-empty list of the
    records committed together (rule 3), in commit order. Appends cannot be
    seen on the wire, so a replay compares the records of all appends in
    order; the split is one the contract allows, and the tests walk the log
    with it.
  - The `message` of a `RUN_ERROR` is the server's text (§9.1), so in
    `appended` and in page and stream bodies it matches any non-empty safe
    text, as in an error body; every other field matches exactly.
  - The replay runs no background recovery: recovery that the clock makes due
    is written by the next exchange that touches the conversation (§5.3
    rule 11), before that exchange reads the log, or after the records of a
    cancel or an archive.
  - Until a server replays them, the Python tests check each file on its own:
    it parses with a closed model and round-trips byte for byte; every request
    expected to succeed matches its route's model, and a body a `422` claims
    is broken breaks the model or a rule of §2.5; every success body matches
    its model, every `error` is a code of §9.2 with its status, an error
    response without one answers a `HEAD`, every `405` carries the `Allow`
    its path's routes give and every response `Tack-Kit-Contract`;
    every `OPTIONS` answers as a preflight with the headers of §7.10 exactly
    when it is one; every stream body splits into
    frames (§8.3) that carry events; the appended records continue the
    conversation's log, and the seeded and appended records pass the checks
    of the `valid/` logs; each append is stamped as §2.4 says from the
    scripted clock; every turn status in a body is the one the log gives
    (§5.3, §7.4, §7.5), a replay and a cancel of an ended turn write only the
    recovery that is due, and only a new turn answers `202`; recovery is
    written exactly when due, by every exchange that touches the conversation
    and answers `2xx` or a code of §7.0 step 9 that only a passed lookup
    reaches (a `404` for a well-formed turn or card id among them), and names
    the first cause, from the handler modes and the lease TTL;
    current and each list page hold the caller's conversations of §7.2 in
    its order, and no expected order rests on a minted id; an events or list
    page holds at most its `limit`, clamped and lowered as §2.7 says; each
    intent `label` is the one §4.1 resolves from the app's capabilities;
    every limit stays positive and at most its default, except that
    `turnMaxSeconds` is at most 86 400 and `turnDefaultSeconds` and
    `turnRequestMaxSeconds` are at most `turnMaxSeconds`; each app intent's
    `maxSeconds` is at most `turnMaxSeconds`; each accepted turn's
    `RUN_STARTED` or `turn_queued` carries the duration §2.7 gives it, and an
    idle conversation's archive run carries `turnDefaultSeconds`; `ids` lists
    the minted ids in the order they first appear. Which check of §7.0 answers a
    request that breaks several, and what a scenario shows beyond these
    checks, are checked by reviewing the fixture's diff.

The expected timelines are written by hand in
`python/src/tack_kit/contract/reader_fixtures.py`, the expected frames in
`stream_fixtures.py` and the expected exchanges in `http_fixtures.py` next to
them; no reader or server produces any of them. The tests that replay the
fixtures are in `python/tests/contract/`, `typescript/core/tests/contract/`
and `typescript/client/tests/contract/`.

---

## 11. Departures from AG-UI

| Topic                      | AG-UI                                                          | tack-kit                                                                                                                      |
| -------------------------- | -------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| Transport                  | One `POST RunAgentInput` → one SSE stream per run, no resume   | Turn routes (typed text, intent, card answer) answer `202` for a new turn; one resumable per-conversation stream plus polling |
| Run input                  | `RunAgentInput` with messages, tools, state                    | Turn routes with `text`, `intent` or card answer; history lives on the server                                                 |
| `toolCallName`             | A dispatchable tool name                                       | A human status label; the internal tool name never leaves the server                                                          |
| Tool arguments and results | `TOOL_CALL_ARGS`, result content                               | Not sent; `TOOL_CALL_RESULT.content` is always `""`                                                                           |
| Required fields            | `timestamp`, `RUN_ERROR.code`, `RUN_FINISHED.outcome` optional | Always sent                                                                                                                   |
| `protocolVersion`          | On `RUN_STARTED`                                               | Not sent                                                                                                                      |
| Activities                 | Snapshots and JSON Patch deltas                                | Snapshots only                                                                                                                |
| Interrupts                 | Pause a run until resumed                                      | Not used; cards are activities that outlive runs                                                                              |
| Late `RUN_ERROR`           | After `RUN_FINISHED`, marks the finished run as failed         | Never sent. It carries no run id, so a reader ends the open run with it and ignores it when no run is open (§5.7)             |

---

## 12. Not in this version

This version of the contract has none of the following: intent once-keys;
informational cards with no actions; a log epoch (to detect a restore below the
cursor); log snapshots; `ACTIVITY_DELTA`
and JSON Patch; AG-UI interrupts; reasoning events; `TOOL_CALL_ARGS`; card
expiry by timer; unarchive, rename or changing a conversation's `context`; AG-UI
`protocolVersion`.

---

## 13. Examples

The log of
[`fixtures/valid/text-turn.records.jsonl`](fixtures/valid/text-turn.records.jsonl):
a typed turn and a reply streamed in three deltas.

```jsonl
{"seq":1,"event":{"type":"RUN_STARTED","timestamp":1764000000100,"threadId":"c1","runId":"t1","metadata":{"tack-kit":{"source":"text","clientTurnId":"k1","maxSeconds":600}}}}
{"seq":2,"event":{"type":"TEXT_MESSAGE_START","timestamp":1764000000100,"messageId":"u1","role":"user"}}
{"seq":3,"event":{"type":"TEXT_MESSAGE_CONTENT","timestamp":1764000000100,"messageId":"u1","delta":"What does this page cover?"}}
{"seq":4,"event":{"type":"TEXT_MESSAGE_END","timestamp":1764000000100,"messageId":"u1"}}
{"seq":5,"event":{"type":"TEXT_MESSAGE_START","timestamp":1764000000200,"messageId":"a1","role":"assistant"}}
{"seq":6,"event":{"type":"TEXT_MESSAGE_CONTENT","timestamp":1764000000300,"messageId":"a1","delta":"It covers "}}
{"seq":7,"event":{"type":"TEXT_MESSAGE_CONTENT","timestamp":1764000000400,"messageId":"a1","delta":"installation, "}}
{"seq":8,"event":{"type":"TEXT_MESSAGE_CONTENT","timestamp":1764000000500,"messageId":"a1","delta":"configuration and upgrades."}}
{"seq":9,"event":{"type":"TEXT_MESSAGE_END","timestamp":1764000000600,"messageId":"a1"}}
{"seq":10,"event":{"type":"RUN_FINISHED","timestamp":1764000000700,"threadId":"c1","runId":"t1","outcome":{"type":"success"}}}
```

HTTP exchanges:

```http
POST /conversations/c1/intents
Content-Type: application/json
Tack-Kit-Contract: 0.2.0

{"clientTurnId":"k1","intent":"summarize_page","pageContext":{"url":"https://example.com/a"}}

→ 202  {"turnId":"t1","status":"running","created":true}
→ 200  {"turnId":"t1","status":"succeeded","created":false}       (the same request, replayed later)
```

```text
GET /conversations/c1 → 200
{"id":"c1","scope":"help-panel","archived":false,"lastSeq":13,"createdAt":1763999990000,"lastActiveAt":1764000005000}

GET /conversations/c1/events?after=11&limit=1 → 200
{"events":[{"seq":12,"event":{…}}],"hasMore":true,"lastSeq":13,"archived":false}

GET /capabilities?scope=help-panel → 200
{"capabilities":[{"id":"summarize","label":"Summarize this page","intent":"summarize_page","icon":"summary"}]}

GET /health → 200
{"status":"ok","contract":"0.2.0","limits":{"bodyMaxBytes":65536,"textMaxChars":4000,"jsonMaxBytes":16384,"jsonMaxDepth":32,"queuedTurnsMax":5,"eventsPageMax":500,"conversationsPageMax":100,"turnMaxSeconds":7200,"turnDefaultSeconds":600,"streamMaxSeconds":300}}

POST /conversations/c1/cards/card1/answer {"clientTurnId":"k9","action":"yes"} → 409
{"code":"card_answered","message":"This card was already answered."}
```

[ag-ui-versioning]: https://github.com/ag-ui-protocol/ag-ui/blob/ed94ca4a3240527d3ef20fd0f0cc63501f44e469/docs/spec/1.0/basic/versioning.mdx
[ag-ui-processing]: https://github.com/ag-ui-protocol/ag-ui/blob/ed94ca4a3240527d3ef20fd0f0cc63501f44e469/docs/spec/1.0/basic/processing.mdx
[ag-ui-lifecycle]: https://github.com/ag-ui-protocol/ag-ui/blob/ed94ca4a3240527d3ef20fd0f0cc63501f44e469/docs/spec/1.0/events/lifecycle.mdx
[ag-ui-passthrough]: https://github.com/ag-ui-protocol/ag-ui/blob/ed94ca4a3240527d3ef20fd0f0cc63501f44e469/docs/spec/1.0/events/passthrough.mdx
[ag-ui-http-sse]: https://github.com/ag-ui-protocol/ag-ui/blob/ed94ca4a3240527d3ef20fd0f0cc63501f44e469/docs/spec/1.0/basic/transports/http-sse.mdx
