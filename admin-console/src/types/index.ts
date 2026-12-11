export interface HealthStatus {
  status: string;
  service: string;
  features: string[];
}

export interface ChatHistory {
  role: string;
  content: string;
}

export interface UserState {
  user_id: string;
  state: string;
  history_count: number;
}

export interface ApiResponse<T = any> {
  ok: boolean;
  data?: T;
  error?: string;
}

export interface Conversation {
  user_id: string;
  state: string;
  messages: ChatHistory[];
  last_active: string;
}

export interface LogEntry {
  timestamp: string;
  level: 'INFO' | 'ERROR' | 'WARNING';
  message: string;
}
