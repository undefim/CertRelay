export const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '/api';

export class ApiClientError extends Error {
  status: number;
  data?: Record<string, unknown>;
  constructor(status: number, message: string, data?: Record<string, unknown>) {
    super(message);
    this.status = status;
    this.data = data;
    this.name = 'ApiClientError';
  }
}

async function request<T>(endpoint: string, options: RequestInit = {}): Promise<T> {
  const response = await requestRaw(endpoint, options);

  // Handle empty responses
  const text = await response.text();
  if (!text) return {} as T;

  try {
    return JSON.parse(text);
  } catch {
    return {} as T;
  }
}

async function requestRaw(endpoint: string, options: RequestInit = {}): Promise<Response> {
  const token = localStorage.getItem('auth_token');
  
  const headers: Record<string, string> = {
    ...(options.headers as Record<string, string>),
  };

  if (options.body !== undefined && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }

  if (token) {
    headers['Authorization'] = `Bearer ${token}`;
  }

  const url = `${API_BASE_URL}${endpoint}`;
  
  const response = await fetch(url, {
    ...options,
    headers,
  });

  if (response.status === 401 && endpoint !== '/auth/login' && token && localStorage.getItem('auth_token') === token) {
    localStorage.removeItem('auth_token');
    window.dispatchEvent(new Event('unauthorized'));
  }

  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const data = body && typeof body === 'object' && !Array.isArray(body)
      ? body as Record<string, unknown>
      : undefined;
    const detail = data?.detail;
    let message = typeof data?.error === 'string' ? data.error : '';
    if (!message && typeof detail === 'string') message = detail;
    if (!message && Array.isArray(detail)) {
      const issue = detail.find(item => item && typeof item.msg === 'string');
      if (issue) {
        const field = Array.isArray(issue.loc) ? issue.loc.slice(1).join('.') : '';
        message = field ? `${field}: ${issue.msg}` : issue.msg;
      }
    }
    throw new ApiClientError(response.status, message || response.statusText || `HTTP ${response.status}`, data);
  }
  return response;
}

function parseFileName(disposition: string | null): string | null {
  if (!disposition) return null;
  const match = disposition.match(/filename="?([^"]+)"?/i);
  return match?.[1] ?? null;
}

export const api = {
  stream: (endpoint: string, signal: AbortSignal) => requestRaw(endpoint, { signal, headers: { Accept: "text/event-stream" } }),
  get: <T>(endpoint: string) => request<T>(endpoint),
  post: <T>(endpoint: string, body?: unknown) => request<T>(endpoint, { method: 'POST', body: body ? JSON.stringify(body) : undefined }),
  patch: <T>(endpoint: string, body: unknown) => request<T>(endpoint, { method: 'PATCH', body: JSON.stringify(body) }),
  put: <T>(endpoint: string, body: unknown) => request<T>(endpoint, { method: 'PUT', body: JSON.stringify(body) }),
  delete: <T>(endpoint: string) => request<T>(endpoint, { method: 'DELETE' }),
  downloadJson: async (endpoint: string) => {
    const response = await requestRaw(endpoint);
    return {
      blob: await response.blob(),
      fileName: parseFileName(response.headers.get('Content-Disposition')),
    };
  },
};
