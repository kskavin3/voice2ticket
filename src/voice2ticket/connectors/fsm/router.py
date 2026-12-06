"""Resolve searches across configured systems and pin each subsequent action to its source."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
from threading import Lock
from time import monotonic

from voice2ticket.config import JiraSettings
from voice2ticket.connectors.base import CreationRejected
from voice2ticket.connectors.jira import JiraConnector
from .common import FsmConnector, JsonClient, ProviderError
from .jobber import Jobber
from .salesforce import Salesforce
from .servicenow import ServiceNow
from .servicetitan import ServiceTitan
from .simpro import Simpro
from .zoho import Zoho


ADAPTERS = {"servicenow": ServiceNow, "salesforce": Salesforce, "servicetitan": ServiceTitan,
            "jobber": Jobber, "simpro": Simpro, "zoho": Zoho}


def required_env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Set {name} before enabling this connector.")
    return value


def token_source(provider, config):
    prefix = provider.upper()
    if "token_url" in config:
        if provider == "jobber":
            raise ValueError("Use a rotated access-token file or access token for Jobber.")
        issuer = JsonClient(config["token_url"], lambda: {})
        form = {"grant_type": "client_credentials", "client_id": required_env(prefix + "_CLIENT_ID"),
                "client_secret": required_env(prefix + "_CLIENT_SECRET")}
        if provider == "zoho":
            form.update(grant_type="refresh_token", refresh_token=required_env("ZOHO_REFRESH_TOKEN"))
        lock = Lock()
        token, expires = "", 0.0

        def fetch():
            nonlocal token, expires
            with lock:
                if monotonic() >= expires:
                    data = issuer.request("POST", "", form=form)
                    if not data.get("access_token"):
                        raise ProviderError(f"{provider} could not issue an access token.")
                    token = data["access_token"]
                    expires = monotonic() + max(0, int(data.get("expires_in", 0)) - 60)
                return token
        return fetch
    if token_file := os.environ.get(prefix + "_ACCESS_TOKEN_FILE"):
        return lambda: Path(token_file).read_text(encoding="utf-8").strip()
    token = required_env(prefix + "_ACCESS_TOKEN")
    return lambda: token


def auth_headers(provider, config):
    headers = {}
    if provider == "jobber":
        headers["X-JOBBER-GRAPHQL-VERSION"] = config["api_version"]
    if provider == "servicetitan":
        headers["ST-App-Key"] = required_env("SERVICETITAN_APP_KEY")
    get_token = token_source(provider, config)
    scheme = "Zoho-oauthtoken" if provider == "zoho" else "Bearer"

    def headers_for_request():
        current = get_token()
        if not current:
            raise ProviderError(f"{provider} access token is empty.")
        return {**headers, "Authorization": f"{scheme} {current}"}

    return headers_for_request


class FsmRouter:
    def __init__(self, providers, sites, identity):
        self.providers = providers
        self.sites = sites
        self.identity = identity
        self.name = " / ".join(getattr(item, "name", "Jira") for item in providers.values())

    @staticmethod
    def tagged(provider, order):
        return replace(order, key=f"{provider}:{order.key}")

    def route(self, key):
        name, sep, native = key.partition(":")
        if not sep or not native or name not in self.providers:
            raise ValueError("Select a work order from the configured providers.")
        return name, self.providers[name], native

    def search(self, **clues):
        def search_one(pair):
            name, connector = pair
            return [self.tagged(name, order) for order in connector.search(**clues)]

        # A partial search cannot establish a unique match.
        with ThreadPoolExecutor(max_workers=len(self.providers)) as pool:
            groups = list(pool.map(search_one, self.providers.items()))
        # Offer at least one candidate per matching source before secondary matches.
        return [group[i] for i in range(3) for group in groups if i < len(group)]

    def get(self, key):
        name, connector, native = self.route(key)
        return self.tagged(name, connector.get(native))

    def recent_comments(self, key):
        _, connector, native = self.route(key)
        return connector.recent_comments(native)

    def available_transitions(self, key):
        _, connector, native = self.route(key)
        return connector.available_transitions(native)

    def apply_update(self, key, update):
        name, connector, native = self.route(key)
        return self.tagged(name, connector.apply_update(native, update))

    def needs_report_checkpoint(self, key):
        return isinstance(self.route(key)[1], FsmConnector)

    def find_report(self, key, operation_id):
        name, connector, native = self.route(key)
        order = connector.find_report(native, operation_id)
        return self.tagged(name, order) if order else None

    def create_visit_order(self, operation_id, summary, site, description=None):
        name, _ = self.creation_target(site)
        order = self.providers[name].create_visit_order(operation_id, summary, site, description)
        return self.tagged(name, order)

    def creation_target(self, site):
        key = site.strip().casefold()
        name = self.sites.get(key)
        if not name:
            raise CreationRejected("No creation profile is configured for this site.")
        return name, getattr(self.providers[name], "sites", {}).get(key, {})

    def recover_creation(self, operation_id, site):
        name, _ = self.creation_target(site)
        order = self.providers[name].find_created_order(operation_id)
        return self.tagged(name, order) if order else None

    def find_created_order(self, operation_id):
        for name in dict.fromkeys(self.sites.values()):
            order = self.providers[name].find_created_order(operation_id)
            if order:
                return self.tagged(name, order)
        return None


def load_router(path):
    config = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    providers, sites, identities = {}, {}, {}
    for name, item in config["providers"].items():
        profiles = item.get("sites", {})
        if not isinstance(profiles, dict):
            raise ValueError("sites must map spoken site names to native creation fields.")
        for site, fields in profiles.items():
            key = site.strip().casefold()
            if not key or key in sites or not isinstance(fields, dict):
                raise ValueError("Each creation site must have one unique name and one field mapping.")
            sites[key] = name
        if name == "jira":
            settings = JiraSettings.from_environment()
            providers[name] = JiraConnector(settings.base_url, settings.email, settings.api_token, settings.project_key)
            identities[name] = [settings.base_url, settings.project_key]
            continue
        if name not in ADAPTERS:
            raise ValueError(f"Unknown FSM provider: {name}")
        base = "https://api.getjobber.com/api/graphql" if name == "jobber" else item["base_url"]
        account = item.get("account")
        if not isinstance(account, str) or not account.strip():
            raise ValueError(f"Identify the connected {name} account in the configuration.")
        client = JsonClient(base, auth_headers(name, item))
        providers[name] = ADAPTERS[name](client, profiles)
        identities[name] = [client.base, account]
    if not providers:
        raise ValueError("Configure at least one FSM provider.")
    identity = sha256(json.dumps([identities, config["providers"]], sort_keys=True).encode()).hexdigest()
    return FsmRouter(providers, sites, identity)
