# p3k.org’s JSON/P Services

For Python3 / [mod_wsgi](https://modwsgi.readthedocs.io).

```shell
# A virtual Python environment is automatically created in the .venv directory
$ make && make server
# – or –
$ make wsgi && make wsgi-server
```

> 💡 [Integration with Google AppEngine](https://github.com/p3k/json3k/tree/gae) is no longer supported.

## Roxy

Roxy is a simple HTTP proxy returning the response of an HTTP request as JSON data:

```shell
curl -G --data-urlencode 'url=https://postman-echo.com/time/now' \
   'http://localhost:8000/roxy'
```

```json
{
  "content": "Mon, 06 Jan 2020 07:26:58 GMT",
  "headers": {
    "Content-Encoding": "gzip",
     "Content-Type": "text/html; charset=utf-8",
     "Date": "Mon, 06 Jan 2020 07:26:58 GMT",
     "ETag": "W/\"1d\"",
     "Server": "nginx",
     "set-cookie": "sails.sid=s%3AS2fABSVzWnUuBKmQoq5LTwFIf7_QN_NG.xmjFxEuq5w2mVp9DLrknr6tNryVW4JnGO4u5N%2F8dk58; Path=/; HttpOnly",
     "Vary": "Accept-Encoding",
     "Content-Length": "49",
     "Connection": "Close",
     "X-Roxy-Url": "https://postman-echo.com/time/now",
     "X-Roxy-Status": 200
  }
}
```

The additional header `X-Roxy-Url` contains either the final URL, in case the request has been redirected, or the original URL otherwise; `X-Roxy-Status` contains the original HTTP status code which might differ from the one returned by a HTTP server caching Roxy responses (which is recommended).

```shell
curl -Gi --data-urlencode 'url=https://postman-echo.com/status/404' \
  'http://localhost:8000/roxy'
```

```plain
HTTP/1.1 404 NOT FOUND
Date: Sun, 15 Nov 2020 21:08:27 GMT
Server: Apache
Content-Length: 79
Access-Control-Allow-Origin: *
X-Roxy-Status: 404
X-Roxy-Error: Not Found
Expires: Sun, 15 Nov 2020 21:09:27 GMT
Connection: close
Content-Type: application/json

{"content": "", "headers": {"X-Roxy-Status": 404, "X-Roxy-Error": "Not Found"}}
```

In the HTTP headers sent by Roxy (not to be confused with those in the JSON payload) the additional `X-Roxy-*` headers mentioned above are included, too. Of the headers of the proxied response only `ETag` and `Last-Modified` are passed on in addition, since the others – `Set-Cookie` above all – would take effect on the origin of Roxy; the JSON payload still lists all of them. In the same spirit, the cookies sent by a client to Roxy are not forwarded to the requested server.

Finally, in case of an error `X-Roxy-Error` contains a more or less descriptive error message, depending on the cause (HTTP status code, forbidden URL etc.); it never contains internal details of a failure

```shell
curl -G --data-urlencode 'url=https://unknown.domain' \
  'http://localhost:8000/roxy'
```

```json
{
  "content": "",
  "headers": {
    "X-Roxy-Status": 500,
    "X-Roxy-Error": "Request failed"
  }
}
```

### Restrictions

Roxy only fetches `http` and `https` URLs; any other scheme (e.g. `file` or `ftp`) is refused with status `400`. Requests to addresses that are not publicly routable – loopback addresses like `localhost`, private networks, link-local addresses like `169.254.169.254` and so on – are refused with status `403`. Requests to Roxy’s own host, even when addressed by its public IP, are refused with status `403`, too, since such a connection would bypass the firewall and restrictions on local clients. The only exception are feed hosts on the same server which the web server names in the environment variable `ROXY_OWN_FEED_HOSTS`, and only on ports `80` and `443`. Names are separated by spaces; a leading dot stands for a domain and all of its subdomains. With Apache and `mod_wsgi`, set it in the location of the application, e.g. `SetEnv ROXY_OWN_FEED_HOSTS "blog.example.org .example.net"`. All these checks apply to every redirect, too. A request taking longer than 30 seconds is cut off with status `504`. Proxies configured in the environment are not used. A `callback` parameter which is not a plain (dotted) function name is refused with status `400`, by Ferris as well.

```shell
curl -G --data-urlencode 'url=http://localhost:8000/' 'http://localhost:8000/roxy'
```

```json
{
  "content": "",
  "headers": {
    "X-Roxy-Status": 403,
    "X-Roxy-Error": "Requests to non-public addresses are not allowed"
  }
}
```

To allow such requests, e.g. for feeds in your intranet or when developing against a local server, create the optional file `local.py` next to `roxy.py` (it is ignored by Git):

```python
allow_private_hosts = True
```

The setting is read when the server starts, so restart it after changing the file. Other URL schemes remain refused.

### JSONP

```shell
curl -G --data-urlencode 'url=https://postman-echo.com/time/now' \
  'http://localhost:8000/roxy?callback=evaluate'
```

```js
evaluate({"content": "Mon, 06 Jan 2020 07:30:53 GMT", "headers": {"Content-Encoding": "gzip", "Content-Type": "text/html; charset=utf-8", "Date": "Mon, 06 Jan 2020 07:30:53 GMT", "ETag": "W/\"1d\"", "Server": "nginx", "set-cookie": "sails.sid=s%3AsPZWnJe5WvmBOFj4iIydYgPGVcx-zccy.VKP6VA7uRXxkYqk%2FuwCCR9aUnMnb2BfmppSs5sC92es; Path=/; HttpOnly", "Vary": "Accept-Encoding", "Content-Length": "49", "Connection": "Close", "X-Roxy-Url": "https://postman-echo.com/time/now", "X-Roxy-Status": 200}})
```

---

## Ferris

Ferris is a simple referrer counter incrementing the hits for each registered URL. Each referrer is assigned to a group which eventually can be requested to provide the list of total hits per referrer in descending order.

```shell
curl -Gi --data-urlencode 'url=http://host.dom' 'http://localhost:8000/ferris?group=foo'

HTTP/1.0 201 CREATED
Content-Type: text/html; charset=utf-8
Content-Length: 1
Server: Werkzeug/0.16.0 Python/3.6.9
Date: Sat, 21 Dec 2019 17:20:52 GMT

1
```

The response body contains the current hit counter of the referrer URL.

A group name may only consist of letters, digits, hyphens and underscores (up to 64 characters), since it is used as the name of the file the records are stored in. Requests with any other group name – as well as ones with metadata that is not valid JSON – are refused with status `400`.

```shell
curl -G --data-urlencode 'url=http://other.server' 'http://localhost:8000/ferris?group=foo'
1

!! # repeat last command
2

!!
3
```

Sending a request without a URL, only with a group (which is required), Ferris returns the referrers seen recently, most hits first:

```shell
curl 'http://localhost:8000/ferris?group=foo'
```

```json
[
  {
    "url": "http://other.server",
    "hits": 3,
    "metadata": {}
  },
  {
    "url": "http://host.dom",
    "hits": 1,
    "metadata": {}
  }
]
```

"Recently" defaults to the last 7 days, regardless of hit count – a single hit yesterday is still shown. An optional `days` query param overrides that window, up to a maximum of 90 (matching how long entries are retained at all – see below); anything outside `1`–`90`, or non-numeric, is refused with status `400`.

```shell
curl -G --data-urlencode 'days=30' 'http://localhost:8000/ferris?group=foo'
```

It is possible to add metadata to a referrer simply by appending it JSON-encoded to the ping URL:

```shell
curl -G --data-urlencode 'metadata={"foo":["bar","baz"]}' --data-urlencode 'url=https://host.dom' 'http://localhost:8000/ferris?group=meta'
1
```

```shell
curl 'http://localhost:8000/ferris?group=meta'
```

```json
[
  {
    "url": "http://host.dom",
    "hits": 1,
    "metadata": {
      "foo": ["bar", "baz"]
    }
  }
]
```

### JSONP

```shell
curl 'http://localhost:8000/ferris?group=foo&callback=evaluate'
```

```js
evaluate([{"url": "http://other.server", "hits": 3, "metadata": {}}, {"url": "http://host.dom", "hits": 1, "metadata": {}}])
```

### Retention

Entries not seen in 90 days are pruned automatically – permanently deleted from disk – the next time the group is requested; there’s no separate cleanup step to run. This is what actually keeps Entrecote’s per-group JSON files bounded in size, together with these limits: a URL may have up to 2048 and its metadata up to 6000 characters, and there may be up to 50 groups. Anything beyond is refused with status `400`. A group holds up to 50,000 entries and 32 MiB; anything added beyond drops the entries seen the longest time ago. Requesting a group which does not exist returns an empty list without creating it.

For a full, immediate wipe of a group instead of waiting on that 90-day window, there’s still a task URL, allowed only from localhost (e.g. from a cronjob):

```shell
curl 'http://localhost:8000/tasks/ferris?group=foo'
True
```

## Deployment

The actual push of this code to a server – rsync plus the swap-in/reload sequence – is handled by [p3k/rss-box](https://github.com/p3k/rss-box)'s deploy tooling (`deploy.sh`'s `deploy-services` case, run via `npm run deploy:services` or the `Deploy (Stage)` workflow), since that’s where the app embedding this service actually lives. What follows here is purely the Apache/WSGI side: how the deployed `wsgi.py` gets served at all.

`make apache-config`, run from wherever this checkout actually lives, prints everything needed – paths, the process group, and (see below) the `LoadModule` line – ready to paste into a site config:

```shell
$ make apache-config
LoadModule wsgi_module /usr/lib/apache2/modules/mod_wsgi.so
WSGIRestrictEmbedded On
WSGISocketPrefix /var/run/apache2/wsgi

WSGIDaemonProcess json3k \
  python-home=/path/to/json3k/.venv \
  home=/path/to/json3k \
  processes=4 \
  threads=15

WSGIScriptAlias /json3k /path/to/json3k/wsgi.py process-group=json3k

<Location /json3k>
   WSGIApplicationGroup %{GLOBAL}
   Require all granted
</Location>
```

`python-home` just needs a venv whose Python matches whatever `LoadModule wsgi_module` was built against – it doesn’t need `mod-wsgi-standalone` installed itself (`make install` deliberately excludes it; only `make wsgi`/`make wsgi-server` do).

### `LoadModule`

Prefer your distro’s own mod_wsgi package (e.g. `apt install libapache2-mod-wsgi-py3` on Debian/Ubuntu) over a venv-bundled `.so`, since it’s built by the same pipeline as the distro’s own Apache and Python – a venv-installed one has no such guarantee and has to be tracked by hand as the system’s Python version changes over time. `make apache-config` reads the actual installed path directly from the package rather than guessing.

In current Apache installations, this line goes into `/etc/apache2/mods-enabled/wsgi.load`.

`wsgi`/`wsgi-server` are a separate, unrelated setup: they run this service under mod_wsgi’s own bundled, private Apache instead, with no relationship to whatever Apache/Python is actually installed on the system. They exist purely for CI – when Renovate bumps the `mod-wsgi-standalone` dependency itself, the test workflow switches from the plain Flask dev server to `wsgi-server` specifically to verify that bump still runs correctly under real mod_wsgi. Not a fallback deployment option, and never a source for a real Apache’s `LoadModule` line – loading a venv-bundled `.so` into a real, separately-installed Apache risks an ABI mismatch.

`WSGISocketPrefix` (`/var/run/apache2/wsgi` in the config above) may need adjusting if that directory is not writable by Apache’s own user, causing an [insufficient permission to create the socket](https://modwsgi.readthedocs.io/en/develop/user-guides/configuration-issues.html#location-of-unix-sockets) error.

### Permissions

`.entrecote/` (Ferris’s referrer database – see above) is the one path this app writes to at runtime, both the JSON files themselves and the lock file `filelock`/PupDB creates to guard concurrent access. Whatever user Apache’s WSGI daemon process runs as needs write access there specifically, on top of read access to everything else.

---

## License

JSONP Services by Tobi Schäfer are licensed under a Creative Commons Attribution-ShareAlike 3.0 Austria License. Based on a work at <https://github.com/p3k/json3k>.

<http://creativecommons.org/licenses/by-sa/3.0/at/deed.en_US>
