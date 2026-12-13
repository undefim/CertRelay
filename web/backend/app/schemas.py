from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field


_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{1,58}[a-z0-9])")
_PROVIDER = re.compile(r"dns_[a-z0-9_]+")
_CREDENTIAL_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_RESERVED_KEYS = {
    "DOMAINS", "LOG_FILE", "STAGING_BASE", "BUNDLED_ACME_HOME", "TELEGRAM_ENABLED",
    "REQUESTED_DOMAIN", "CONFIG_FILE", "DNS_TEST_ONLY", "CLI_FORCE_REISSUE", "BULK_TG_MODE",
    "HTTP_HEADER", "CSR_PATH", "USER_PATH", "SYSLOG", "SYSLOG_LEVEL",
    "RENEW_DAYS_BEFORE", "FORCE_REISSUE", "CA_HOME", "CERT_HOME", "LE_WORKING_DIR",
    "PATH", "IFS", "ENV", "HOME", "SHELL", "CDPATH", "GLOBIGNORE", "PS4", "SHELLOPTS",
    "TMPDIR", "TMP", "TEMP", "PYTHONPATH", "PYTHONHOME", "PERL5LIB", "PERL5OPT",
    "RUBYOPT", "NODE_OPTIONS", "GIT_SSH_COMMAND", "CURL_HOME", "CURL_CA_BUNDLE",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "CONFIG_HOME", "ACCOUNT_CONF_PATH", "OPENSSL",
    "PROXY", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
}
_RESERVED_PREFIXES = (
    "ACME_", "WEBDAV_", "TG_", "BASH", "LD_", "DYLD_", "SSL_SYNC_", "DNS_PROVIDER",
    "DOMAIN_", "CERT_", "CA_", "OPENSSL_", "LE_", "LC_", "DEFAULT_", "PROJECT_", "_",
)


def validate_domain(value: str) -> str:
    domain = value.strip().lower().strip(".")
    if len(domain) > 253 or not _DOMAIN.fullmatch(domain):
        raise ValueError("Enter a valid DNS domain such as example.com")
    return domain


def validate_provider(value: str) -> str:
    if not _PROVIDER.fullmatch(value):
        raise ValueError("DNS provider must be an acme.sh plugin identifier (dns_...)")
    return value


def validate_credentials(values: dict[str, str]) -> dict[str, str]:
    for key, value in values.items():
        if (not _CREDENTIAL_KEY.fullmatch(key) or key.upper() in _RESERVED_KEYS
                or key.upper().startswith(_RESERVED_PREFIXES)):
            raise ValueError("DNS credential keys must be valid, non-reserved environment variable names")
        if "\x00" in value:
            raise ValueError("DNS credential values cannot contain NUL")
    return values


DomainName = Annotated[str, AfterValidator(validate_domain)]
DnsProvider = Annotated[str, AfterValidator(validate_provider)]
DnsCredentials = Annotated[dict[str, str], AfterValidator(validate_credentials)]


class LoginRequest(BaseModel):
    username: str
    password: str


class AuthStatusResponse(BaseModel):
    initialized: bool
    setupRequired: bool


class AuthAccountResponse(BaseModel):
    username: str


class AuthAccountUpdateResponse(AuthAccountResponse):
    token: str


class BootstrapRequest(BaseModel):
    username: str
    password: str


class AccountUpdateRequest(BaseModel):
    username: str
    currentPassword: str
    newPassword: str = ""


class DomainCreate(BaseModel):
    domain: DomainName
    dnsChannelId: str
    enabled: bool = True


class DomainPatch(BaseModel):
    domain: DomainName | None = None
    dnsChannelId: str | None = None
    enabled: bool | None = None


class BulkDomainActionRequest(BaseModel):
    ids: list[str] = Field(default_factory=list)
    action: str


class DnsChannelCreate(BaseModel):
    name: str
    provider: DnsProvider
    credentials: DnsCredentials = Field(default_factory=dict)


class DnsChannelPatch(BaseModel):
    name: str | None = None
    provider: DnsProvider | None = None
    credentials: DnsCredentials | None = None


class NodeCreate(BaseModel):
    name: str
    ip: str = ""
    certDir: str = "/etc/nginx/ssl"


class NodePatch(BaseModel):
    name: str | None = None
    ip: str | None = None
    certDir: str | None = None
    lastError: str | None = None


class AssignmentUpdate(BaseModel):
    domainIds: list[str]


class NodeCommandRequest(BaseModel):
    domainIds: list[str] = Field(default_factory=list)


class WebDavSettings(BaseModel):
    url: str
    auth: str


class TelegramSettings(BaseModel):
    botToken: str
    chatId: str


class AcmeSettings(BaseModel):
    acmeHome: str
    stagingBase: str
    defaultRenewDays: int = Field(ge=1, le=60)
    defaultCa: str = "letsencrypt"
    accountEmail: str = ""


class NodeAccessSettings(BaseModel):
    batchSize: int = Field(default=3, ge=1, le=100)
    publicBaseUrl: str = ""


class SettingsPayload(BaseModel):
    webdav: WebDavSettings
    telegram: TelegramSettings
    acme: AcmeSettings
    node: NodeAccessSettings = Field(default_factory=NodeAccessSettings)


class BackupDnsChannel(BaseModel):
    id: str
    name: str
    provider: DnsProvider
    credentials: DnsCredentials = Field(default_factory=dict)
    createdAt: str
    updatedAt: str


class BackupDomain(BaseModel):
    id: str
    domain: DomainName
    enabled: bool = True
    dnsChannelId: str
    expiresAt: str | None = None
    lastIssuedAt: str | None = None
    lastSyncAt: str | None = None
    certSha256: str | None = None
    status: str = "pending"
    lastError: str | None = None
    createdAt: str
    updatedAt: str


class BackupNode(BaseModel):
    id: str
    name: str
    ip: str = ""
    isOnline: bool = False
    lastHeartbeatAt: str | None = None
    certDir: str = "/etc/nginx/ssl"
    lastError: str | None = None
    tokenHash: str
    createdAt: str
    updatedAt: str


class BackupAssignment(BaseModel):
    pausedRelease: str | None = None
    rollbackSha256: str | None = None
    id: str
    nodeId: str
    domainId: str
    desiredSha256: str | None = None
    deployedSha256: str | None = None
    status: str = "pending"
    lastDeployAt: str | None = None
    expiresAt: str | None = None
    lastError: str | None = None
    createdAt: str
    updatedAt: str


class BackupPayload(BaseModel):
    version: int = 1
    exportedAt: str
    settings: SettingsPayload
    dnsChannels: list[BackupDnsChannel] = Field(default_factory=list)
    domains: list[BackupDomain] = Field(default_factory=list)
    nodes: list[BackupNode] = Field(default_factory=list)
    assignments: list[BackupAssignment] = Field(default_factory=list)


class NodeHeartbeat(BaseModel):
    hostname: str | None = None
    ip: str | None = None
    version: str | None = None
    certDir: str | None = None
    hasUpgradeKey: bool | None = None


CertificateDigest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class RollbackRequest(BaseModel):
    domainId: str
    sha256: CertificateDigest


class NodeReportItem(BaseModel):
    backupSha256: list[CertificateDigest] = Field(default_factory=list, max_length=3)
    tlsVerified: bool | None = None
    domainId: str
    domainName: str | None = None
    deployedSha256: str | None = None
    status: str
    expiresAt: str | None = None
    lastError: str | None = None


class NodeReport(BaseModel):
    items: list[NodeReportItem]


class NodeCommandAck(BaseModel):
    status: str = "completed"
    error: str | None = None
    summary: str | None = None
