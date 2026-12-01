// core/services/orders.service.ts
// Servicio Angular para consultar órdenes desde el backend (GET /api/v1/orders)

import { Injectable } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';
import { environment } from '../../../environments/environment';

export type OrderStatus =
  | 'pending'
  | 'processing'
  | 'completed'
  | 'with_issues'
  | 'delayed'
  | 'cancelled';

export interface OrderItem {
  id: number;
  sku: string;
  product_name?: string | null;
  quantity: number;
  unit_price: number;
  subtotal: number;
}

export interface OrderWorkOrderBrief {
  id: number;
  order_number: string;
  status: string;
  assigned_operario_email?: string | null;
  dispatched_by_email?: string | null;
  created_at?: string | null;
  dispatched_at?: string | null;
  cancelled_at?: string | null;
  cancellation_reason?: string | null;
  items_count: number;
  total_units: number;
}

export interface OrderStatusHistoryEntry {
  id: number;
  order_id: number;
  from_status?: string | null;
  to_status: string;
  reason?: string | null;
  changed_by_id?: number | null;
  changed_by_name?: string | null;
  changed_by_role?: string | null;
  trigger_work_order_id?: number | null;
  created_at: string;
}

export interface Order {
  id: number;
  external_order_id: string;
  source_external_id?: string | null;
  customer_id: string;
  customer_name: string;
  customer_email: string;
  total: number;
  status: OrderStatus | string;
  status_label?: string | null;
  status_reason?: string | null;
  status_updated_by_id?: number | null;
  status_updated_by_name?: string | null;
  status_updated_at?: string | null;
  payment_status?: string; // pending | paid
  received_at: string;
  event_timestamp: string;
  completed_at?: string | null;
  cancelled_at?: string | null;
  work_orders_count?: number;
  work_orders_completed_count?: number;
  items: OrderItem[];
  work_orders?: OrderWorkOrderBrief[];
  status_history?: OrderStatusHistoryEntry[];
}

export interface OrderCreateItem {
  sku: string;
  quantity: number;
  unit_price?: number | null;
}

export interface OrderCreatePayload {
  customer_id?: string;
  customer_name: string;
  customer_email?: string;
  payment_status?: string;
  items: OrderCreateItem[];
}

export interface PreparedOrderItem {
  sku: string;
  product_name: string;
  quantity: number;
  available_qty: number;
}

export interface InsufficientStockItem {
  sku: string;
  product_name: string;
  requested: number;
  available: number;
}

export interface PrepareWorkOrderResponse {
  ok: boolean;
  order_id: number;
  external_order_id: string;
  customer_name: string;
  order_status?: string;
  items: PreparedOrderItem[];
  insufficient_items: InsufficientStockItem[];
  error_message?: string | null;
}

@Injectable({ providedIn: 'root' })
export class OrdersService {
  private readonly baseUrl = `${environment.apiUrl}/api/v1/orders`;

  constructor(private http: HttpClient) {}

  /**
   * Lista órdenes, opcionalmente filtradas por status o texto de búsqueda (ORD-XXXX / cliente).
   */
  getOrders(status?: string, limit = 100, q?: string): Observable<Order[]> {
    let params = new HttpParams().set('limit', limit);
    if (status) params = params.set('status', status);
    if (q && q.trim()) params = params.set('q', q.trim());
    return this.http.get<Order[]>(this.baseUrl, { params });
  }

  getOrder(id: number): Observable<Order> {
    return this.http.get<Order>(`${this.baseUrl}/${id}`);
  }

  createOrder(payload: OrderCreatePayload): Observable<Order> {
    return this.http.post<Order>(this.baseUrl, payload);
  }

  updateOrderStatus(id: number, status: OrderStatus | string, reason?: string | null): Observable<Order> {
    return this.http.patch<Order>(`${this.baseUrl}/${id}/status`, {
      status,
      reason: reason?.trim() || null,
    });
  }

  reopenOrder(id: number, reason: string): Observable<Order> {
    return this.http.post<Order>(`${this.baseUrl}/${id}/reopen`, { reason: reason.trim() });
  }

  prepareWorkOrder(
    orderRef: string,
    existingQuantities: Record<string, number>
  ): Observable<PrepareWorkOrderResponse> {
    return this.http.post<PrepareWorkOrderResponse>(`${this.baseUrl}/prepare-work-order`, {
      order_ref: orderRef,
      existing_quantities: existingQuantities,
    });
  }
}
