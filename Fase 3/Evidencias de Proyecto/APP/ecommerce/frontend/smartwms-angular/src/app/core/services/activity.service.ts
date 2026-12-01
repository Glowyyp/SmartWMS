// core/services/activity.service.ts
// Servicio Angular para Actividad, Productividad, Auditoría (LOG), Demanda de Productos y Exportación BI

import { Injectable } from '@angular/core';
import { HttpClient, HttpParams, HttpResponse } from '@angular/common/http';
import { Observable } from 'rxjs';
import { environment } from '../../../environments/environment';

export type ActivityPeriod = 'daily' | 'weekly' | 'monthly' | 'annual';
export type ExportFormat = 'xlsx' | 'csv';
export type ExportDataset =
  | 'all'
  | 'usuarios'
  | 'pedidos'
  | 'metricas'
  | 'productos'
  | 'actividad'
  | 'inventario'
  | 'demanda'
  | 'demanda_detalle'
  | 'sesiones';

export interface SessionLog {
  id: number;
  user_id: number;
  user_name: string;
  role: string;
  client_type: string;
  started_at: string;
  last_activity_at: string;
  ended_at: string | null;
  duration_seconds: number;
  status: 'active' | 'closed' | 'timeout' | string;
  disconnect_reason: string | null;
  is_online: boolean;
}

export interface DailyActivityPoint {
  date: string;
  label: string;
  duration_seconds: number;
  sessions_count: number;
  active_users_count: number;
  orders_completed: number;
  units_requested: number;
}

export interface CompletedOrderSummary {
  id: number;
  order_number: string;
  source_order_id?: number | null;
  source_order_code?: string | null;
  status: string;
  created_at: string;
  dispatched_at: string | null;
  prep_seconds: number;
  total_units: number;
  items_count: number;
  packages_count: number;
}

export interface AuditLogEntry {
  id: number;
  user_id: number | null;
  user_name: string;
  user_role: string;
  user_role_label: string;
  action_type: string;
  action_label: string;
  description: string;
  entity_type: string | null;
  entity_id: string | null;
  entity_name: string | null;
  order_id?: number | null;
  order_code?: string | null;
  work_order_id?: number | null;
  work_order_number?: string | null;
  quantity_delta: number | null;
  created_at: string;
}

export interface ProductDemandItem {
  product_id: number | null;
  sku: string;
  product_name: string;
  total_units: number;
  orders_count: number;
  share_percent: number;
  previous_period_units: number;
  evolution_percent: number;
  trend: 'up' | 'down' | 'stable' | 'new';
  last_requested_at: string | null;
}

export interface DemandTimelinePoint {
  date: string;
  label: string;
  units_requested: number;
  orders_count: number;
}

export interface ProductDemand {
  period: string;
  period_label: string;
  window_start: string;
  window_end: string;
  total_units_requested: number;
  total_completed_orders: number;
  unique_products_count: number;
  most_requested: ProductDemandItem[];
  least_requested: ProductDemandItem[];
  timeline: DemandTimelinePoint[];
}

export interface UserActivitySummary {
  user_id: number;
  user_name: string;
  full_name: string | null;
  email: string | null;
  role: string;
  is_active: boolean;
  is_online: boolean;
  total_sessions: number;
  total_duration_seconds: number;
  period_sessions_count: number;
  period_duration_seconds: number;
  avg_session_seconds: number;
  today_duration_seconds: number;
  week_duration_seconds: number;
  sessions_last_7_days: number;
  sessions_last_30_days: number;
  active_days_last_30_days: number;
  avg_sessions_per_active_day: number;
  frequency_label: string;
  last_login_at: string | null;
  last_activity_at: string | null;
  last_client_type: string | null;
  // Productividad
  orders_completed_total: number;
  orders_completed_period: number;
  units_picked_period: number;
  avg_prep_seconds: number;
  total_prep_seconds: number;
  avg_prep_seconds_all_time: number;
  total_prep_seconds_all_time: number;
}

export interface ActivityOverviewSummary {
  period: string;
  period_label: string;
  window_start: string | null;
  window_end: string | null;
  total_users: number;
  online_users: number;
  offline_users: number;
  active_sessions_count: number;
  total_sessions_count: number;
  total_usage_seconds: number;
  period_usage_seconds: number;
  session_timeout_seconds: number;
  total_orders_completed_period: number;
  total_orders_completed_all_time: number;
  avg_prep_seconds_period: number;
  total_prep_seconds_period: number;
  total_units_requested_period: number;
  audit_events_period: number;
}

export interface ActivityOverview {
  summary: ActivityOverviewSummary;
  users: UserActivitySummary[];
  daily_activity: DailyActivityPoint[];
  recent_activity: SessionLog[];
  product_demand: ProductDemand;
  recent_audit_logs: AuditLogEntry[];
}

export interface UserActivityDetail {
  user: UserActivitySummary;
  period: string;
  period_label: string;
  daily_activity: DailyActivityPoint[];
  sessions: SessionLog[];
  completed_orders: CompletedOrderSummary[];
  audit_logs: AuditLogEntry[];
}

export function formatDuration(totalSeconds: number | null | undefined): string {
  const secs = Math.max(0, Math.floor(Number(totalSeconds || 0)));
  if (secs === 0) return '0s';
  const days = Math.floor(secs / 86400);
  const hours = Math.floor((secs % 86400) / 3600);
  const minutes = Math.floor((secs % 3600) / 60);
  const remSecs = secs % 60;

  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return minutes > 0 ? `${hours}h ${minutes}m` : `${hours}h`;
  if (minutes > 0) return remSecs > 0 ? `${minutes}m ${remSecs}s` : `${minutes}m`;
  return `${remSecs}s`;
}

export function formatCompactDuration(totalSeconds: number | null | undefined): string {
  const secs = Math.max(0, Math.floor(Number(totalSeconds || 0)));
  if (secs === 0) return '0m';
  if (secs < 60) return `${secs}s`;
  if (secs < 3600) return `${Math.round(secs / 60)}m`;
  const hrs = secs / 3600;
  return `${hrs.toFixed(1)}h`;
}

@Injectable({ providedIn: 'root' })
export class ActivityService {
  private readonly baseUrl = `${environment.apiUrl}/api/v1/activity`;

  constructor(private http: HttpClient) {}

  getOverview(period: ActivityPeriod = 'weekly'): Observable<ActivityOverview> {
    const params = new HttpParams().set('period', period);
    return this.http.get<ActivityOverview>(`${this.baseUrl}/overview`, { params });
  }

  getUserDetail(userId: number, period: ActivityPeriod = 'weekly', limit = 50): Observable<UserActivityDetail> {
    const params = new HttpParams()
      .set('period', period)
      .set('limit', String(limit));
    return this.http.get<UserActivityDetail>(`${this.baseUrl}/users/${userId}`, { params });
  }

  getSessions(options?: { userId?: number; status?: string; limit?: number }): Observable<SessionLog[]> {
    let params = new HttpParams();
    if (options?.userId !== undefined) params = params.set('user_id', String(options.userId));
    if (options?.status) params = params.set('status', options.status);
    if (options?.limit) params = params.set('limit', String(options.limit));
    return this.http.get<SessionLog[]>(`${this.baseUrl}/sessions`, { params });
  }

  getAuditLogs(options?: {
    period?: ActivityPeriod | 'all';
    actionType?: string;
    userId?: number;
    search?: string;
    orderCode?: string;
    workOrderNumber?: string;
    limit?: number;
  }): Observable<AuditLogEntry[]> {
    let params = new HttpParams();
    if (options?.period) params = params.set('period', options.period);
    if (options?.actionType && options.actionType !== 'all') {
      params = params.set('action_type', options.actionType);
    }
    if (options?.userId !== undefined) params = params.set('user_id', String(options.userId));
    if (options?.search && options.search.trim()) params = params.set('search', options.search.trim());
    if (options?.orderCode && options.orderCode.trim()) params = params.set('order_code', options.orderCode.trim());
    if (options?.workOrderNumber && options.workOrderNumber.trim()) {
      params = params.set('work_order_number', options.workOrderNumber.trim());
    }
    if (options?.limit) params = params.set('limit', String(options.limit));
    return this.http.get<AuditLogEntry[]>(`${this.baseUrl}/audit-logs`, { params });
  }

  getProductDemand(period: ActivityPeriod = 'weekly'): Observable<ProductDemand> {
    const params = new HttpParams().set('period', period);
    return this.http.get<ProductDemand>(`${this.baseUrl}/demand`, { params });
  }

  exportReport(
    format: ExportFormat,
    period: ActivityPeriod,
    dataset: ExportDataset = 'all'
  ): Observable<HttpResponse<Blob>> {
    const params = new HttpParams()
      .set('format', format)
      .set('period', period)
      .set('dataset', dataset);
    return this.http.get(`${this.baseUrl}/export`, {
      params,
      responseType: 'blob',
      observe: 'response',
    });
  }
}
