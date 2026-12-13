export interface PaginatedResponse<T> {
  data: T[];
  total: number;
}

export interface ApiError {
  error: string;
  code?: string;
  details?: Record<string, unknown>;
}

export interface AuthStatus {
  initialized: boolean;
  setupRequired: boolean;
}

export interface AuthAccount {
  username: string;
}

export interface Domain {
  id: string;
  domain: string;
  enabled: boolean;
  dnsChannelId: string;
  expiresAt: string | null;
  daysRemaining: number | null;
  lastIssuedAt: string | null;
  lastSyncAt: string | null;
  certSha256: string | null;
  status: 'active' | 'expiring' | 'expired' | 'error' | 'pending';
}

export interface CertNode {
  id: string;
  name: string;
  ip: string;
  isOnline: boolean;
  lastHeartbeatAt: string | null;
  offlineAt: string | null;
  agentVersion: string | null;
  latestAgentVersion: string;
  updateAvailable: boolean;
  supportsSelfUpdate: boolean;
  hasUpgradeKey?: boolean | null;
  certDir: string;
  assignedDomainsCount: number;
  lastError: string | null;
}

export interface NodeAssignment {
  id: string;
  nodeId: string;
  domainId: string;
  domainName?: string;
  desiredSha256: string | null;
  deployedSha256: string | null;
  backupSha256?: string[];
  rollbackSha256?: string | null;
  tlsVerified?: boolean | null;
  tlsCheckedAt?: string | null;
  status: 'synced' | 'pending' | 'error';
  lastDeployAt: string | null;
  expiresAt: string | null;
  lastError: string | null;
}

export interface NodeDetailResponse extends CertNode {
  assignments: NodeAssignment[];
  recentEvents: SystemEvent[];
}

export interface DnsChannel {
  id: string;
  name: string;
  provider: string;
  credentials: Record<string, string>; // Masked on the frontend
  createdAt: string;
}

export interface Job {
  id: string;
  type: 'issue' | 'renew' | 'sync' | 'deploy' | 'delete' | 'upgrade' | 'test_dns';
  targetId: string; // domainId, nodeId, etc.
  targetName?: string;
  status: 'running' | 'success' | 'failed' | 'pending';
  startedAt: string | null;
  endedAt: string | null;
  durationMs: number | null;
  error: string | null;
}

export interface SystemEvent {
  id: string;
  type: 'node_heartbeat' | 'node_notify_failed' | 'node_token_rotated' | 'job_started' | 'job_finished' | 'deploy_success' | 'deploy_failed' | 'backup_failed' | 'cert_expiring';
  level: 'info' | 'warning' | 'error' | 'success';
  message: string;
  createdAt: string;
  payload: Record<string, unknown>;
}

export interface DashboardStats {
  onlineNodes: number;
  totalNodes: number;
  totalDomains: number;
  expiringSoon: number;
  failedJobs: number;
}

export interface Rollout {
  domainId: string;
  domain: string;
  total: number;
  completed: number;
  wave: number | null;
  waves: number;
  paused: boolean;
  held: string[];
  waiting: string[];
  failed: string[];
  /** Offline nodes that rejoin the rollout once they send a heartbeat. */
  deferred?: string[];
  verified: number;
}

export interface AuditEntry {
  id: number;
  actor: string;
  method: string;
  operation: string;
  target: string | null;
  status: number;
  createdAt: string;
}

export interface OverviewResponse {
  rollouts?: Rollout[];
  automation?: { checkIntervalSeconds: number; renewDays: number; lastCheckAt: string | null; pendingDeployments: number };
  stats: DashboardStats;
  certificates: Domain[];
  nodes: CertNode[];
  recentEvents: SystemEvent[];
}

export interface Settings {
  webdav: {
    url: string;
    auth: string;
  };
  telegram: {
    botToken: string;
    chatId: string;
  };
  acme: {
    acmeHome: string;
    stagingBase: string;
    defaultRenewDays: number;
    defaultCa: string;
    accountEmail: string;
  };
  node: {
    batchSize?: number;
    publicBaseUrl: string;
  };
}

export interface BackupDnsChannel {
  id: string;
  name: string;
  provider: string;
  credentials: Record<string, string>;
  createdAt: string;
  updatedAt: string;
}

export interface BackupDomain {
  id: string;
  domain: string;
  enabled: boolean;
  dnsChannelId: string;
  expiresAt: string | null;
  lastIssuedAt: string | null;
  lastSyncAt: string | null;
  certSha256: string | null;
  status: string;
  lastError: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface BackupNode {
  id: string;
  name: string;
  ip: string;
  isOnline: boolean;
  lastHeartbeatAt: string | null;
  certDir: string;
  lastError: string | null;
  tokenHash: string;
  createdAt: string;
  updatedAt: string;
}

export interface BackupAssignment {
  id: string;
  nodeId: string;
  domainId: string;
  desiredSha256: string | null;
  deployedSha256: string | null;
  status: string;
  lastDeployAt: string | null;
  expiresAt: string | null;
  lastError: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface BackupPayload {
  version: number;
  exportedAt: string;
  settings: Settings;
  dnsChannels: BackupDnsChannel[];
  domains: BackupDomain[];
  nodes: BackupNode[];
  assignments: BackupAssignment[];
}
