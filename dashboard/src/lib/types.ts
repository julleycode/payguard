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
  spent_today: number;
  total_spent: number;
  total_transactions: number;
}

export interface Violation {
  id: number;
  timestamp: string;
  rule_name: string;
  severity: string;
  description: string;
  agent_address: string;
}

export interface Stats {
  total_transactions: number;
  total_volume_usd: number;
  blocked_transactions: number;
  flagged_transactions: number;
  total_violations: number;
  agents: { address: string; transactions: number; spend_usd: number }[];
}

export interface TimelineBucket {
  timestamp: string;
  total: number;
  flagged: number;
  blocked: number;
  volume: number;
  avg_score: number;
}

export interface AuditReport {
  id: number;
  timestamp: string;
  report_type: string;
  agent_address: string | null;
  risk_level: string;
  total_transactions: number;
  flagged_count: number;
  blocked_count: number;
  summary: string;
  recommendations: string[];
  llm_analysis: Record<string, unknown>;
}
