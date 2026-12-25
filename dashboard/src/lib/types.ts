export interface Transaction {
  id: number;
  timestamp: string;
  sender: string;
  receiver: string;
  amount_usd: number;
  endpoint: string;
  method: string;
  status: string;
  policy_decision: string | null;
  policy_reason: string | null;
  anomaly_score: number | null;
  flagged: boolean;
  tx_hash: string | null;
}

export interface Agent {
  address: string;
  name: string;
  status: string;
  daily_cap: number;
  max_per_tx: number;
  approve_above: number | null;
  spent_today: number;
  total_spent: number;
  total_transactions: number;
  managed: boolean;
  recipients: string[] | null;
  contracts: Record<string, string> | null;
}

export interface Status {
  stopped: boolean;
  network: string;
  testnet_mode: boolean;
  wallets_enabled: boolean;
  receipt_key: string;
  watcher: { running: boolean; last_success: string | null; error: string | null };
}

export interface Waiting {
  id: string;
  created_at: string;
  address: string;
  action: string;
  receiver: string;
  amount_usd: number;
}

export interface Stats {
  total_transactions: number;
  total_volume_usd: number;
  blocked_transactions: number;
  blocked_volume_usd: number;
}

export interface TimelineBucket {
  timestamp: string;
  total: number;
  passed: number;
  blocked: number;
}

export interface AuditReport {
  id: number;
  timestamp: string;
  risk_level: string;
  total_transactions: number;
  flagged_count: number;
  blocked_count: number;
  summary: string;
  recommendations: string[];
}

export interface ReceiptExport {
  agent: string;
  receipts: {
    transaction_id: number;
    body: string;
    hash: string;
    signature: string;
    public_key: string;
  }[];
  policies: Record<string, string>;
}

export interface ReceiptCheck {
  valid: boolean;
  receipts: number;
  at?: number;
  problem?: string;
}

export interface Demo {
  names: Record<string, string>;
  thief_balance: number;
  attacks: { id: string; title: string; detail: string }[];
}
