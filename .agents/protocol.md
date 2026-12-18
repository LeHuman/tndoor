# Sanitized My2N cloud protocol notes

These notes come from inspecting the My2N Android app (version 5.3.1,
versionCode 22236) and from testing dummy and user-supplied requests. The API is
**unofficial and undocumented**; endpoints and payloads may change. No real
account, site, or device data belongs in this file.

## Endpoint flow

```text
1. login               POST /middleware/api/mobile/v1/auth
2. mobile devices      GET  /middleware/api/mobile/v1/users/current/devices?limit=1000&offset=0
3. door access devices GET  /middleware/api/mvsdk/v1/phonebook-with-device-list
4. open door           POST /middleware/api/mvsdk/v1/users/current/open-door
```

All paths are relative to a normalized base URL, default `https://my2n.com/`.

### 1. Login

- Request: `POST {base}middleware/api/mobile/v1/auth`
- Headers: `Content-Type: application/json; charset=UTF-8` (added by the
  transport for the JSON body); no auth header.
- Body: compact JSON, field order preserved:

  ```json
  {"username":"user@example.com","password":"account-password"}
  ```

- Response: JSON with `accessToken` (string). Other fields are ignored.
- Errors: 401 invalid credentials; 403 account rejected; other status + detail.

### 2. Mobile device list

- Request: `GET {base}middleware/api/mobile/v1/users/current/devices?limit=1000&offset=0`
- Headers: `x-api-key: <token>` for regular tokens; `Authorization: Bearer
  <token>` when the token starts with `ory_`.
- Response: top-level `results` array. Relevant fields per entry:

  ```json
  {
    "id": 123456,
    "name": "Example device",
    "type": "2N IP",
    "services": {
      "MOBILE_VIDEO": {},
      "CREDENTIALS": {"id": 789, "password": "device-service-password"}
    }
  }
  ```

  `services.CREDENTIALS.id` and `.password` are the Basic-auth credentials for
  the mvsdk endpoints. Entries without `CREDENTIALS` cannot be used for API
  opening.

### 3. Door access devices (phonebook)

- Request: `GET {base}middleware/api/mvsdk/v1/phonebook-with-device-list`
- Headers: `Authorization: Basic base64(ISO-8859-1("<credentials.id>:<credentials.password>"))`
- Response: JSON object with `devices[]`. Relevant fields:

  ```json
  {
    "devices": [
      {
        "deviceId": "123456",
        "name": "Example intercom",
        "callingService": {"sipNumber": "5551234", "answerMode": "AUTO"},
        "switches": [
          {"index": 1, "name": "Main", "dtmfCode": "00*"},
          {"index": 2, "name": "2"}
        ],
        "features": ["UNLOCK_OVER_API"],
        "deviceType": "2.14.0.0",
        "deviceGroup": "2N"
      }
    ]
  }
  ```

- `deviceId` is the access-device ID used in the open-door body. It is **not**
  the mobile API device `id`.
- `switches[].index` is the integer sent as `switch`. `dtmfCode` is optional.
- API opening is advertised by `"UNLOCK_OVER_API"` in `features`.
- 401 means the Basic credentials were rejected.

### 4. Open door

- Request: `POST {base}middleware/api/mvsdk/v1/users/current/open-door`
- Headers: `Authorization: Basic ...` using the same `CREDENTIALS`
  id/password as the phonebook request. `Content-Type`/`Content-Length` are
  appended for the body.
- Body: compact JSON, field order preserved:

  ```json
  {"deviceId":"<access-device-id>","switch":1}
  ```

- Success: any 2xx status is success (observed `204 No Content` with an empty
  body).
- Errors:
  - `403` with JSON `errorCode` `IV78` -> not authorized.
  - `403` with JSON `errorCode` `IV79` -> switch not supported.
  - `401` -> device credentials rejected.
  - `500` / `503` -> temporary unavailability.
  - `504` -> timeout.
  - A gateway can wrap an upstream error as
    `{"code":"ER05","message":"{\"detail\":null,\"errorCode\":null,\"message\":null,\"uuid\":\"...\"}"}`.
    Using the mobile device ID instead of the access-device ID produced this
    wrapper with HTTP 500.

## Wire layout (OkHttp / Retrofit emulation)

The app uses OkHttp 4.12.0. For HTTP/1.1 the CLI emits headers in this order:

1. Retrofit `@Header` parameters in method order (`Authorization` or `x-api-key`).
2. `Content-Type: application/json; charset=UTF-8` and `Content-Length` when a
   body is present. (`BridgeInterceptor` appends these via `Request.Builder.header`,
   which removes and re-adds the header.)
3. `Host` (with non-default port if present; IPv6 bracketed).
4. `Connection: Keep-Alive`.
5. `Accept-Encoding: gzip`.
6. `User-Agent: okhttp/4.12.0`.
7. `traceparent: 00-<32 hex>-<16 hex>-01` (random per request, appended by the
   app's network interceptor in `el4.a`).

No `Accept` header is sent. Request bodies are compact JSON with UTF-8 encoding
and preserved field order. Responses with `Content-Encoding: gzip` are
decompressed.

Redirect semantics (OkHttp `RetryAndFollowUpInterceptor`):

- 301, 302, 303: switch non-GET/HEAD requests to GET, drop the body, and remove
  `Content-Type`, `Content-Length`, and `Transfer-Encoding`.
- 307, 308: preserve method and body.
- `Authorization` is removed if the redirect changes origin.
- Up to 5 redirects; relative `Location` values are resolved with `urljoin`.
- HTTPS requests can tunnel through environment-configured proxies
  (`HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`, honoring `NO_PROXY`).

## Base URL normalization

Mirrors the app's `it9.a` helper with case-sensitive checks:

```text
if not starts_with("https://"):
    if starts_with("http://"): replace first "http://" with "https://"
    else: prepend "https://"
if not ends_with("/"): append "/"
remove "middleware/api/hipmo/"
remove "middleware/api/hipmc/v1/"
```

Consequences: `my2n.com` -> `https://my2n.com/`; `http://my2n.com` ->
`https://my2n.com/`; uppercase `HTTP://` is not recognized and gets `https://`
prepended; legacy middleware path segments are stripped.

## App code map (for future reference)

Decompiled sources are not tracked; names below are from the 5.3.1 app and help
locate logic if the APK needs to be re-inspected.

- `z32`: Retrofit interface for mvsdk endpoints (`sip-proxy`, `device`,
  `phonebook-with-device-list`, `users/current/open-door`).
- `OpenDoorRequest` / `OpenDoorRequestJsonAdapter`: `deviceId` then `switch`.
- `OpenDoorOverApiHandler` (`cz.quanti.android.usermy2n.uc.b`): calls the
  open-door endpoint with Basic auth from `My2nDeviceCredentials`; maps 2xx to
  SUCCESS, 403 `IV78`/`IV79`, 500/503 temporary unavailable, 504 timeout.
- `My2nDevice` / `My2nDeviceCredentials`: build credentials from
  `services.CREDENTIALS` (`id` as decimal string, raw `password`, raw URL).
- `uv9.b`: ISO-8859-1 Basic auth builder.
- `el4.a`, `sg0`, `mt5`, `ty9`, `a42`: OkHttp/Retrofit client construction,
  interceptors, `traceparent`, and device API provider.
- `GetDevicePhonebookInfoHandler` / `UpdatePhonebookHandler`: parse
  `phonebook-with-device-list` into contact rows carrying the access-device
  `deviceId` and switch indexes.
- `SelectDeviceOfMy2nUserHandler`: stores the selected mobile device's
  `CREDENTIALS` username/password in the app database; `DataStore` reads
  `extended_device_info_entity` to build `sp2` and `My2nDeviceCredentials`.
- `OpenDoorUseCase` / dashboard `OpenDoorHandler`: pass the access-device
  `deviceId` and selected `Switch.index` into the open-door handler.

## Known unknowns

- Whether other accounts have multiple mobile devices/phonebooks or duplicate
  access-device IDs is untested. The CLI collects all phonebook doors from all
  mobile devices that carry credentials and asks for `--device` when multiple
  openable doors exist (or uses the stored default).
- The exact meaning of gateway code `ER05` beyond "upstream 500 wrapper" is
  undocumented.
- No endpoint was found for API access logs; `mvsdk/v1/call-log` is for call
  audit submission only.
