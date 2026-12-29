#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# Copyright 2019 Tobi Schäfer.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import json
import logging
import re
import zlib

from codecs import lookup
from datetime import datetime, timedelta, timezone
from gzip import compress
from http import HTTPStatus
from http.client import HTTPConnection, HTTPSConnection
from io import StringIO
from ipaddress import ip_address, ip_network
from socket import (
    AF_INET,
    AF_INET6,
    SHUT_RDWR,
    SOCK_DGRAM,
    SOCK_STREAM,
    create_connection,
    getaddrinfo,
    socket
)
from threading import Timer, local
from wsgiref.handlers import format_date_time

from urllib.error import HTTPError
from urllib.request import (
    HTTPDefaultErrorHandler,
    HTTPErrorProcessor,
    HTTPHandler,
    HTTPRedirectHandler,
    HTTPSHandler,
    OpenerDirector,
    Request,
    UnknownHandler
)
# Local settings are optional, see `local.py` in the README
try:
    from local import allow_private_hosts
except ImportError:
    allow_private_hosts = False


# The headers of the proxied response that are passed on with the response of
# Roxy. Any other would take effect on the origin of the proxy: `Set-Cookie`
# could set its cookies, `Strict-Transport-Security` or `Clear-Site-Data`
# would apply to it, and `Cache-Control` would undo the caching set by Roxy
PASSED_HEADERS = ('etag', 'last-modified')


def is_passed_header(name):
    name = name.lower()
    return name in PASSED_HEADERS or name.startswith('x-roxy-')


class ForbiddenUrl(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


# Bounds how much of another server’s bandwidth (and this one’s) a single
# request can spend – this is a public, unauthenticated proxy, so nothing
# else stops a request for an arbitrarily large file. Applied to both the
# raw bytes read off the wire and, separately, the decompressed size (a
# small gzip payload can still expand into a much larger one)
MAX_CONTENT_LENGTH = 10 * 1024 * 1024


# The timeout of a connection only applies to each single read, so a server
# sending its response bit by bit could keep a worker busy forever
MAX_FETCH_TIME = 30


# A connection of this host to its own public address passes neither the
# firewall nor restrictions on local clients, so Roxy refuses it – except for
# the feed hosts named by the web server (see the README), and only on the ports
# anyone else can reach, too
FEED_HOSTS_VARIABLE = 'ROXY_OWN_FEED_HOSTS'
PUBLIC_PORTS = (80, 443)


# A JSONP callback ends up in a script served from this origin, so it must not
# be anything but a (dotted) function name
CALLBACK_PATTERN = re.compile(r'[A-Za-z_$][A-Za-z0-9_$.]{0,127}')


def is_valid_callback(callback):
    return not callback or CALLBACK_PATTERN.fullmatch(callback) is not None


# Decoding these takes quadratic time, so a large document declaring one of them
# would keep a worker busy for ages
SLOW_CODECS = ('idna', 'punycode')


# An XML document’s declared encoding, which must be within its very first
# bytes if present at all
XML_ENCODING_PATTERN = re.compile(rb'^\s*<\?xml[^>]*\bencoding=["\']([^"\']+)["\']')


def get_declared_charset(content_type, content):
    # The transport-level charset, when given, takes priority over the
    # document’s own encoding declaration
    if content_type:
        match = re.search(r';\s*charset=["\']?([^;"\'\s]+)', content_type, re.IGNORECASE)

        if match:
            return match.group(1)

    match = XML_ENCODING_PATTERN.match(content[:200])

    if match:
        return match.group(1).decode('ascii', 'ignore')

    return None


def decode_content(content, content_type):
    # Neither a bogus declared charset nor a feed that isn’t actually UTF-8
    # should make this raise; Latin-1 never fails to decode, so it is always
    # the last resort, not the first guess
    for charset in (get_declared_charset(content_type, content), 'utf-8-sig'):
        if not charset:
            continue

        try:
            if lookup(charset).name not in SLOW_CODECS:
                return content.decode(charset)
        except (LookupError, UnicodeDecodeError):
            pass

    return content.decode('iso-8859-1')


def check_scheme(request):
    # Rely on the request’s own URL parsing to avoid any mismatch with what is opened eventually
    if request.type not in ('http', 'https'):
        raise ForbiddenUrl(400, 'Only http and https URLs are supported')


# IPv6 ranges which embed IPv4 addresses, including non-public ones, and do not
# necessarily count as non-global: IPv4-compatible, IPv4-translated, NAT64 and
# 6to4
EMBEDDING_NETWORKS = tuple(map(
    ip_network,
    ('::/96', '::ffff:0:0:0/96', '64:ff9b::/96', '2002::/16')
))


def is_public(address):
    ip = ip_address(address.partition('%')[0])

    # Look at the embedded IPv4 address of IPv4-mapped addresses like `::ffff:127.0.0.1`
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped

    return ip.is_global and not any(ip in network for network in EMBEDDING_NETWORKS)


def is_own(address):
    family = AF_INET6 if ':' in address else AF_INET

    # Binding to an address only works if it belongs to this host
    with socket(family, SOCK_DGRAM) as probe:
        try:
            probe.bind((address, 0))
        except OSError:
            return False

    return True


# The deadline of the request handled by the current thread
current = local()


class Deadline:
    """Cuts the connections of a request which takes too long"""

    def __init__(self, seconds):
        self.expired = False
        self.sockets = []
        self.timer = Timer(seconds, self.expire)
        self.timer.daemon = True

    def __enter__(self):
        current.deadline = self
        self.timer.start()
        return self

    def __exit__(self, *args):
        self.timer.cancel()
        self.timer.join()

        for sock in self.sockets:
            sock.close()

    def watch(self, sock):
        # A duplicate still refers to the connection after TLS has taken over
        # the original socket
        self.sockets.append(sock.dup())

        if self.expired:
            self.expire()

    def expire(self):
        self.expired = True

        for sock in self.sockets:
            try:
                sock.shutdown(SHUT_RDWR)
            except OSError:
                pass


def is_feed_host(host, port, feed_hosts):
    host = host.lower()

    # A leading dot stands for the domain itself and all of its subdomains
    return port in PUBLIC_PORTS and any(
        host == name.lstrip('.') or (name.startswith('.') and host.endswith(name))
        for name in feed_hosts
    )


def create_public_connection(address, *args, **kwargs):
    host, port = address
    addresses = [info[4][0] for info in getaddrinfo(host, port, type=SOCK_STREAM)]

    if not allow_private_hosts and not all(map(is_public, addresses)):
        raise ForbiddenUrl(403, 'Requests to non-public addresses are not allowed')

    if (not allow_private_hosts and not is_feed_host(host, port, current.feed_hosts)
            and any(map(is_own, addresses))):
        raise ForbiddenUrl(403, 'Requests to the proxy host are not allowed')

    error = None

    # Connect to the addresses just checked instead of resolving the host name a
    # second time, so DNS rebinding cannot sneak in a different address
    for ip in addresses:
        try:
            connection = create_connection((ip, port), *args, **kwargs)
            current.deadline.watch(connection)
            return connection
        except OSError as exc:
            error = exc

    raise error


class PublicHTTPConnection(HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = create_public_connection


class PublicHTTPSConnection(HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = create_public_connection


class PublicHTTPHandler(HTTPHandler):
    def do_open(self, http_class, req, **http_conn_args):
        return super().do_open(PublicHTTPConnection, req, **http_conn_args)


class PublicHTTPSHandler(HTTPSHandler):
    def do_open(self, http_class, req, **http_conn_args):
        return super().do_open(PublicHTTPSConnection, req, **http_conn_args)


class PublicRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        request = super().redirect_request(*args, **kwargs)

        if request:
            check_scheme(request)

        return request


# Unlike `urllib.request.urlopen` this opener has neither a file, FTP nor data
# handler, nor does it use a proxy set in the environment, and every connection – including those following a redirect – goes
# through `create_public_connection`
opener = OpenerDirector()

for handler in (
    UnknownHandler(),
    PublicHTTPHandler(),
    PublicHTTPSHandler(),
    PublicRedirectHandler(),
    HTTPDefaultErrorHandler(),
    HTTPErrorProcessor()
):
    opener.add_handler(handler)


def get_status_phrase(code):
    try:
        return HTTPStatus(code).phrase
    except ValueError:
        return 'Unknown Status'


def get_url(url, request_headers, feed_hosts=()):
    content = ''
    message = ''
    headers = {}
    status = 200

    deadline = Deadline(MAX_FETCH_TIME)
    current.feed_hosts = feed_hosts

    try:
        with deadline:
            request = Request(url, None, request_headers)
            check_scheme(request)
            response = opener.open(request, None, 3)

            headers.update(response.headers)

            url = headers['X-Roxy-Url'] = response.geturl()
            status = headers['X-Roxy-Status'] = response.status

            etag = headers.get('ETag')

            if etag:
                # Remove suffix like `-gzip` from etag to make it work
                headers['ETag'] = re.sub('-[^"]+("?)$', '\\1', etag)

            raw_content = response.read(MAX_CONTENT_LENGTH + 1)

            # A cut connection looks like the end of the response
            if deadline.expired:
                raise ForbiddenUrl(504, 'Request took too long')

            if len(raw_content) > MAX_CONTENT_LENGTH:
                raise ForbiddenUrl(502, 'Response too large to proxy')

            # Some servers send deflate although it was not asked for
            if response.headers.get('Content-Encoding', '').lower() in ('gzip', 'deflate'):
                # Adding 32 detects whether there is a gzip or a zlib header
                decompressor = zlib.decompressobj(32 + zlib.MAX_WBITS)
                content = decompressor.decompress(raw_content, MAX_CONTENT_LENGTH)

                if decompressor.unconsumed_tail:
                    raise ForbiddenUrl(502, 'Response too large to proxy')
            else:
                content = raw_content

    except HTTPError as error:
        status = headers['X-Roxy-Status'] = error.getcode()
        message = headers['X-Roxy-Error'] = get_status_phrase(status)

    except ForbiddenUrl as error:
        status = headers['X-Roxy-Status'] = error.status
        message = headers['X-Roxy-Error'] = str(error)

    except Exception as error:
        # The exception could reveal internal details, so do not pass it on,
        # only log it – escaped and cut off since it can quote the other server
        logging.warning('Request for %.500r failed: %.500r', url, error)
        status = headers['X-Roxy-Status'] = 504 if deadline.expired else 500
        message = headers['X-Roxy-Error'] = \
            'Request took too long' if deadline.expired else 'Request failed'

    else:
        content_type = headers.get('Content-Type')

        if content_type and (content_type.startswith('text/') or
                             content_type.startswith('application/') or
                             content_type.endswith('xml')):
            content = decode_content(content, content_type)

    return {
        'status': status,
        'content': content,
        'headers': headers,
        'message': message,
        'url': url
    }


def roxy(request, make_response):
    response_headers = {
        'Access-Control-Allow-Origin': '*',
        'Content-Type': 'application/json'
    }

    def send_response(status = 200, headers = {}, content = ''):
        response = make_response(content, status)
        response.headers = headers
        return response

    url = request.args.get('url')
    callback = request.args.get('callback')

    if not url or not is_valid_callback(callback):
        return send_response(400, response_headers)

    content = None
    now = datetime.now(timezone.utc)

    resource = {
        'content': '',
        'date': now,
        'headers': {},
        'status': 200
    }

    headers = { 'Accept-Encoding': 'gzip' }

    def set_header(header_name, value):
        if value:
            headers[header_name] = value

    # The cookies of the client belong to the origin of the proxy, so they must
    # not be sent to any other server
    set_header('Accept', request.headers.get('Accept'))
    set_header('Referer', request.referrer)
    set_header('User-Agent', str(request.user_agent))

    feed_hosts = request.environ.get(FEED_HOSTS_VARIABLE, '').lower().split()
    data = get_url(url, headers, feed_hosts)
    content = data.get('content')

    if content: resource['content'] = content

    resource.update({
        'headers': data.get('headers'),
        'status': data.get('status')
    })

    for key in resource['headers']:
        if is_passed_header(key):
            response_headers.setdefault(key, resource['headers'].get(key))

    response_headers['Expires'] = format_date_time(now.timestamp() + 60)

    data = ''
    content = None
    status = resource.get('status') or 200

    if request.method == 'GET':
        content = resource.get('content')

        try:
            content = content.decode('utf-8')
        except:
            pass

        data = json.dumps({
            'content': content,
            'headers': resource.get('headers')
        })

        if status == 304:
            # If request was unconditional we need to return 200 with content no matter what
            for key in request.headers.keys():
                if key.startswith('If-'): continue
                status = 200
                break

    if callback:
        response_headers['Content-Type'] = 'application/javascript'
        data = '%s(%s)' % (callback, data)

    if request.headers.get('Accept-Encoding', '').find('gzip') > -1:
        response_headers['Content-Encoding'] = 'gzip'
        data = compress(data.encode('utf-8'))

    return send_response(status, response_headers, data)
