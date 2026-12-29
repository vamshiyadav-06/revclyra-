"""docker-compose.local.yml: the laptop overlay on the production stack. Pure file checks (no Docker).

The overlay must stay isolated from any other "sap_brim_prod" project on the same machine, publish only
on localhost, and keep the routing of the production Caddyfile while serving plain HTTP."""

import ipaddress
import re

import yaml

from backend.app.config import ROOT_DIR

PROD_COMPOSE = ROOT_DIR / "docker-compose.prod.yml"
LOCAL_COMPOSE = ROOT_DIR / "docker-compose.local.yml"
PROD_CADDYFILE = ROOT_DIR / "frontend" / "Caddyfile"
LOCAL_CADDYFILE = ROOT_DIR / "docker" / "local" / "Caddyfile"


class _ComposeLoader(yaml.SafeLoader):
    """Safe loader that understands Compose's !override / !reset merge tags and rejects duplicate keys."""


def _construct_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _value in node.value:
        key = loader.construct_object(key_node, deep=deep)
        assert key not in seen, f"duplicate key {key!r} at line {key_node.start_mark.line + 1}"
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


def _construct_merge_tag(loader, node):
    if isinstance(node, yaml.MappingNode):
        return _construct_mapping(loader, node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node)


_ComposeLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)
_ComposeLoader.add_constructor("!override", _construct_merge_tag)
_ComposeLoader.add_constructor("!reset", _construct_merge_tag)


def _load(path):
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_ComposeLoader)


def _routes(caddyfile_text):
    return re.findall(r"^\s*handle\s+(\S+)\s*\{\s*\n\s*reverse_proxy\s+(\S+)", caddyfile_text, re.MULTILINE)


def test_overlay_uses_its_own_project_and_image_names():
    prod, local = _load(PROD_COMPOSE), _load(LOCAL_COMPOSE)
    assert local["name"] != prod["name"]
    prod_images = {svc["image"] for svc in prod["services"].values() if "image" in svc}
    for name in prod["services"]:
        image = local["services"][name]["image"]
        assert image.endswith(":local") and image not in prod_images, name


def test_overlay_publishes_only_on_localhost():
    local = _load(LOCAL_COMPOSE)
    published = {name: svc["ports"] for name, svc in local["services"].items() if "ports" in svc}
    assert set(published) == {"postgres", "web"}
    for ports in published.values():
        for port in ports:
            assert port.startswith("127.0.0.1:"), port
    assert "redis" not in published and "backend" not in published


def test_published_postgres_joins_a_non_internal_network():
    # Docker does not publish ports of a container attached only to internal networks.
    local = _load(LOCAL_COMPOSE)
    networks = local["services"]["postgres"]["networks"]
    assert "host_access" in networks
    assert not local["networks"]["host_access"].get("internal", False)


def test_backend_trusts_exactly_the_caddy_address_inside_the_local_subnet():
    local = _load(LOCAL_COMPOSE)
    web_ip = local["services"]["web"]["networks"]["internal"]["ipv4_address"]
    subnet = ipaddress.ip_network(local["networks"]["internal"]["ipam"]["config"][0]["subnet"])
    assert local["services"]["backend"]["environment"]["TRUSTED_PROXIES"] == web_ip
    assert ipaddress.ip_address(web_ip) in subnet
    prod_default = ipaddress.ip_network("172.29.250.0/24")
    assert not subnet.overlaps(prod_default), "must not collide with a running production-default stack"


def test_backend_runs_in_development_through_the_egress_proxy():
    env = _load(LOCAL_COMPOSE)["services"]["backend"]["environment"]
    assert env["ENVIRONMENT"] == "development"
    assert env["OUTBOUND_HTTP_PROXY_URL"] == "http://egress-proxy:3128"
    assert "http://localhost:8080" in env["ALLOWED_ORIGINS"].split(",")
    assert _load(LOCAL_COMPOSE)["services"]["ingest-worker"]["environment"]["ENVIRONMENT"] == "development"


def test_baked_embedding_profile_matches_the_runtime_profile():
    # The image runs with HF_HUB_OFFLINE=1, so a runtime profile that was not baked cannot load.
    services = _load(LOCAL_COMPOSE)["services"]
    baked = services["backend"]["build"]["args"]["RAG_DENSE_EMBEDDING_PROFILE"]
    assert services["backend"]["environment"]["RAG_DENSE_EMBEDDING_PROFILE"] == baked
    assert services["ingest-worker"]["environment"]["RAG_DENSE_EMBEDDING_PROFILE"] == baked


def test_local_caddyfile_is_plain_http_with_the_production_routes():
    local_text = LOCAL_CADDYFILE.read_text(encoding="utf-8")
    assert re.search(r"^:80\s*\{", local_text, re.MULTILINE)
    assert not re.search(r"^\s*tls\b", local_text, re.MULTILINE)
    assert "Strict-Transport-Security" not in local_text
    assert _routes(local_text) == _routes(PROD_CADDYFILE.read_text(encoding="utf-8"))
    assert "flush_interval -1" in local_text
    assert "import /etc/caddy/access/{$ACCESS_MODE:open}.caddy" in local_text
    web = _load(LOCAL_COMPOSE)["services"]["web"]
    assert "./docker/local/Caddyfile:/etc/caddy/Caddyfile:ro" in web["volumes"]


def test_host_nginx_overlay_publishes_only_the_loopback_port_and_trusts_only_the_gateway():
    overlay = _load(ROOT_DIR / "docker-compose.nginx.yml")
    assert set(overlay["services"]) == {"backend", "web"}
    web, backend = overlay["services"]["web"], overlay["services"]["backend"]
    assert web["ports"] == ["${WEB_BIND:-127.0.0.1}:${HTTP_PORT:-8085}:80"]  # !override: replaces 80, 443 and 443/udp
    assert "ports: !override" in (ROOT_DIR / "docker-compose.nginx.yml").read_text(encoding="utf-8")
    gateway = "${EDGE_GATEWAY:-172.29.252.1}"
    assert web["environment"] == {"CADDY_SCHEME": "http", "NGINX_IP": gateway}
    assert backend["environment"] == {"TRUSTED_PROXIES": "${WEB_IP:-172.29.250.10}," + gateway}
    network = overlay["networks"]["edge"]["ipam"]["config"][0]
    assert network["gateway"] == gateway
    subnet = ipaddress.ip_network(re.search(r":-([0-9./]+)", network["subnet"]).group(1))
    assert ipaddress.ip_address("172.29.252.1") in subnet
    assert not subnet.overlaps(ipaddress.ip_network("172.29.250.0/24"))
    http = (ROOT_DIR / "frontend" / "caddy" / "scheme" / "http.caddy").read_text(encoding="utf-8")
    assert re.findall(r"trusted_proxies (.+)", http) == ["static {$NGINX_IP}"] and "tls {" not in http


def test_the_backend_finds_the_visitor_behind_nginx_and_ignores_forged_addresses():
    """The X-Forwarded-For chain in host-Nginx mode is "<whatever the visitor sent>, visitor, gateway"."""
    import asyncio

    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    seen = {}

    async def app(scope, receive, send):
        seen.update(client=scope["client"][0], scheme=scope["scheme"])

    middleware = ProxyHeadersMiddleware(app, trusted_hosts=["172.29.250.10", "172.29.252.1"])

    def visit(peer, forwarded):
        asyncio.run(middleware({"type": "http", "client": (peer, 1), "scheme": "http", "headers": [
            (b"x-forwarded-for", forwarded), (b"x-forwarded-proto", b"https")]}, None, None))
        return seen["client"], seen["scheme"]

    assert visit("172.29.250.10", b"203.0.113.7, 172.29.252.1") == ("203.0.113.7", "https")
    assert visit("172.29.250.10", b"198.51.100.1, 203.0.113.7, 172.29.252.1") == ("203.0.113.7", "https")
    assert visit("172.29.250.99", b"203.0.113.7") == ("172.29.250.99", "http")  # not our proxy: nothing is believed


def test_overlay_holds_no_secrets():
    text = LOCAL_COMPOSE.read_text(encoding="utf-8")
    for key in ("PASSWORD:", "API_KEY:", "JWT_SECRET:", "DATABASE_URL:", "REDIS_URL:"):
        assert key not in text, key
