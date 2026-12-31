"""IPv4 SSDP discovery and AVTransport control. No media server is started."""

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

import aiohttp

_TARGET = "urn:schemas-upnp-org:device:MediaRenderer:1"
_QUERY = ('M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\n'
          f'MX: 1\r\nST: {_TARGET}\r\n\r\n').encode()
_SERVICE = "urn:schemas-upnp-org:service:AVTransport:"
_SOAP = "http://schemas.xmlsoap.org/soap/envelope/"


def _host(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or parsed.username is not None or not parsed.hostname:
        raise ValueError("Use an HTTP media URL without credentials")
    return parsed.hostname


def _xml(raw):
    text = raw.decode("utf-8-sig")
    if "<!DOCTYPE" in text or "<!ENTITY" in text or "\0" in text:
        raise ValueError("Invalid player description")
    return ET.fromstring(text)


async def _request(method, url, **kwargs):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as client:
        async with client.request(method, url, allow_redirects=False, **kwargs) as response:
            if not 200 <= response.status < 300:
                raise OSError(f"Player returned HTTP {response.status}")
            data = bytearray()
            async for chunk in response.content.iter_chunked(8192):
                data.extend(chunk)
                if len(data) > 256 * 1024:
                    raise ValueError("Oversized player response")
            return bytes(data)


async def describe(location, address):
    if _host(location) != address or not ipaddress.ip_address(address).is_private:
        raise ValueError("Unexpected discovery host")
    root = _xml(await _request("GET", location))
    base = root.findtext("{*}URLBase") or location
    for service in root.findall(".//{*}service"):
        kind = service.findtext("{*}serviceType", "")
        if kind.startswith(_SERVICE) and kind[len(_SERVICE):].isdigit():
            url = urljoin(base, service.findtext("{*}controlURL", ""))
            if _host(url) != address:
                raise ValueError("Unexpected control host")
            return dict(name=root.findtext(".//{*}friendlyName", address), control=url, service=kind)
    raise ValueError("No AVTransport service")


async def _responses(timeout):
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        await loop.sock_sendto(sock, _QUERY, ("239.255.255.250", 1900))
        try:
            async with asyncio.timeout(timeout):
                while True:
                    data, peer = await loop.sock_recvfrom(sock, 8192)
                    yield data, peer[0]
        except TimeoutError:
            return


async def discover(timeout=2):
    locations = {}
    async for raw, address in _responses(timeout):
        for line in raw.decode("latin1").splitlines():
            name, _, value = line.partition(":")
            if name.lower() == "location":
                locations[value.strip()] = address
        if len(locations) >= 24:
            break
    results = await asyncio.gather(*(describe(url, peer) for url, peer in locations.items()),
                                   return_exceptions=True)
    return [player for player in results if isinstance(player, dict)]


async def play(player, url):
    """The caller must provide a URL reachable from the player."""
    _host(url)
    service = player["service"]
    for action, fields in (("SetAVTransportURI", {"CurrentURI": url, "CurrentURIMetaData": ""}),
                           ("Play", {"Speed": "1"})):
        envelope = ET.Element("s:Envelope", {"xmlns:s": _SOAP,
                              "s:encodingStyle": "http://schemas.xmlsoap.org/soap/encoding/"})
        body = ET.SubElement(envelope, "s:Body")
        command = ET.SubElement(body, "u:" + action, {"xmlns:u": service})
        for name, value in {"InstanceID": "0", **fields}.items():
            ET.SubElement(command, name).text = value
        headers = {"Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{service}#{action}"'}
        result = await _request("POST", player["control"], data=ET.tostring(envelope, encoding="utf-8"),
                                headers=headers)
        if result and _xml(result).find(".//{*}Fault") is not None:
            raise OSError("The player rejected playback")
