// core/services/work-orders.service.ts
// Servicio Angular para el sistema de Pedidos de Bodega (Work Orders)

import { Injectable } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';
import { environment } from '../../../environments/environment';

export interface WorkOrderItemOut {
  id: number;
  sku: string;
  product_name: string;
  quantity: number;
  unit_price?: number | null;
  subtotal?: number | null;
}

export interface WorkOrderPackage {
  id: number;
  length: number | null;
  width: number | null;
  height: number | null;
  weight: number | null;
  created_at: string;
}

export interface WorkOrderStatusHistory {
  id: number;
  work_order_id: number;
  from_status: string | null;
  to_status: string;
  changed_by_id?: number | null;
  changed_by_email?: string | null;
  notes?: string | null;
  created_at: string;
}

export interface WorkOrder {
  id: number;
  order_number: string;
  source_order_id?: number | null;
  source_order_code?: string | null;
  source_order_status?: string | null;
  source_order_customer?: string | null;
  status: 'por_asignar' | 'waiting_stock' | 'pending' | 'assigned' | 'in_preparation' | 'in_progress' | 'dispatched' | 'cancelled' | string;
  created_by_id?: number | null;
  created_by_email: string | null;
  assigned_operario_id?: number | null;
  assigned_operario_email: string | null;
  dispatched_by_id?: number | null;
  dispatched_by_email: string | null;
  cancelled_by_id?: number | null;
  cancelled_by_email?: string | null;
  cancellation_reason?: string | null;
  created_at: string;
  dispatched_at: string | null;
  cancelled_at: string | null;
  total_weight: number | null;
  total_volume: number | null;
  packages_count: number;
  total_items?: number;
  total_amount?: number;
  items: WorkOrderItemOut[];
  packages: WorkOrderPackage[];
  status_history?: WorkOrderStatusHistory[];
}

export interface Operario {
  id: number;
  email: string;
  full_name: string | null;
}

export interface WorkOrderItemIn {
  sku: string;
  quantity: number;
}

export interface WorkOrderCreate {
  source_order_id?: number | null;
  source_order_code?: string | null;
  items: WorkOrderItemIn[];
  assigned_operario_id?: number | null;
  assigned_operario_email?: string | null;
}

export interface WorkOrderUpdate {
  status?: string | null;
  assigned_operario_id?: number | null;
  assigned_operario_email?: string | null;
  items?: WorkOrderItemIn[];
}

@Injectable({ providedIn: 'root' })
export class WorkOrdersService {
  private readonly baseUrl = `${environment.apiUrl}/api/v1/work-orders`;

  constructor(private http: HttpClient) {}

  /** Lista todos los pedidos, opcionalmente filtrados por status, operario u orden asociada */
  getWorkOrders(
    status?: string,
    assignedTo?: string,
    sourceOrderId?: number,
    sourceOrderCode?: string
  ): Observable<WorkOrder[]> {
    let params = new HttpParams();
    if (status) params = params.set('status', status);
    if (assignedTo) params = params.set('assigned_to', assignedTo);
    if (sourceOrderId !== undefined && sourceOrderId !== null) {
      params = params.set('source_order_id', String(sourceOrderId));
    }
    if (sourceOrderCode && sourceOrderCode.trim()) {
      params = params.set('source_order_code', sourceOrderCode.trim());
    }
    return this.http.get<WorkOrder[]>(this.baseUrl, { params });
  }

  /** Detalle de un pedido */
  getWorkOrder(id: number): Observable<WorkOrder> {
    return this.http.get<WorkOrder>(`${this.baseUrl}/${id}`);
  }

  /** Crear un pedido (supervisor) — requiere orden asociada obligatoria */
  createWorkOrder(payload: WorkOrderCreate): Observable<WorkOrder> {
    return this.http.post<WorkOrder>(this.baseUrl, payload);
  }

  /** Editar un pedido completo (supervisor) */
  updateWorkOrder(id: number, payload: WorkOrderUpdate): Observable<WorkOrder> {
    return this.http.put<WorkOrder>(`${this.baseUrl}/${id}`, payload);
  }

  /** Iniciar preparación del pedido (mueve la orden padre a En proceso automáticamente) */
  startPreparation(id: number): Observable<WorkOrder> {
    return this.http.post<WorkOrder>(`${this.baseUrl}/${id}/start-preparation`, {});
  }

  /** Despachar un pedido (operario) */
  dispatch(id: number, payload?: any): Observable<WorkOrder> {
    return this.http.post<WorkOrder>(`${this.baseUrl}/${id}/dispatch`, payload || {});
  }

  /** Cancelar un pedido (supervisor) */
  cancel(id: number, reason?: string | null): Observable<WorkOrder> {
    return this.http.post<WorkOrder>(`${this.baseUrl}/${id}/cancel`, {
      reason: reason?.trim() || null,
    });
  }

  /** Asignar un pedido a un operario */
  assignWorkOrder(id: number, assigned_operario_id: number | null, assigned_operario_email: string | null): Observable<WorkOrder> {
    return this.http.put<WorkOrder>(`${this.baseUrl}/${id}/assign`, {
      assigned_operario_id,
      assigned_operario_email
    });
  }

  /** Lista operarios activos disponibles para asignar pedidos */
  getOperarios(): Observable<Operario[]> {
    return this.http.get<Operario[]>(`${this.baseUrl}/operarios`);
  }

  /** Historial de estados y cambios de un pedido */
  getOrderHistory(id: number): Observable<WorkOrderStatusHistory[]> {
    return this.http.get<WorkOrderStatusHistory[]>(`${this.baseUrl}/${id}/history`);
  }
}

