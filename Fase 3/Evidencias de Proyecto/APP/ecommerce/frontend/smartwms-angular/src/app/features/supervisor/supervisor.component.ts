// features/supervisor/supervisor.component.ts
// Panel del Supervisor / Jefe de Bodega — SmartWMS

import {
  Component, OnInit, OnDestroy, signal, computed
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { RouterModule } from '@angular/router';
import { FormsModule } from '@angular/forms';
import { MatIconModule } from '@angular/material/icon';
import { MatButtonModule } from '@angular/material/button';
import { MatTabsModule } from '@angular/material/tabs';
import { MatTableModule } from '@angular/material/table';
import { MatChipsModule } from '@angular/material/chips';
import { MatTooltipModule } from '@angular/material/tooltip';
import { MatProgressBarModule } from '@angular/material/progress-bar';
import { MatBadgeModule } from '@angular/material/badge';
import { MatSelectModule } from '@angular/material/select';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatInputModule } from '@angular/material/input';
import { MatDialogModule } from '@angular/material/dialog';
import { MatSnackBar, MatSnackBarModule } from '@angular/material/snack-bar';

import { AuthService } from '../../core/services/auth.service';
import {
  OrdersService,
  Order,
  OrderStatus,
  OrderWorkOrderBrief,
  InsufficientStockItem,
} from '../../core/services/orders.service';
import {
  InventoryService,
  ProductInventory,
  PendingReception,
  StockStatus,
  STOCK_DEDUCTION_REASONS,
  resolveStockStatus,
  getStockStatusLabel,
  getStockStatusChipClass,
} from '../../core/services/inventory.service';
import { UsersService, UserRecord } from '../../core/services/users.service';
import {
  ActivityService,
  ActivityOverview,
  ActivityPeriod,
  AuditLogEntry,
  ExportDataset,
  ExportFormat,
  ProductDemandItem,
  UserActivitySummary,
  UserActivityDetail,
  SessionLog,
  formatDuration,
  formatCompactDuration,
} from '../../core/services/activity.service';
import { WorkOrdersService, WorkOrder, WorkOrderItemIn, WorkOrderUpdate, Operario } from '../../core/services/work-orders.service';
import {
  LayoutService, LayoutLocation, LayoutZone, PutawayMovement, LocationItemDetail
} from '../../core/services/layout.service';
import { IotService, IotTelemetryReading } from '../../core/services/iot.service';
import { generateCode128SvgDataUri } from '../../core/utils/barcode.util';
import { ChatbotComponent } from '../../shared/chatbot/chatbot.component';
import { Subscription, interval, forkJoin, of } from 'rxjs';
import { switchMap, exhaustMap, startWith, catchError, filter } from 'rxjs/operators';

type OrderStatusOption = OrderStatus;

interface NewOrderLine {
  sku: string;
  product_name: string;
  available_qty: number;
  quantity: number;
}

interface ManualOrderLine {
  sku: string;
  product_name: string;
  quantity: number;
  unit_price: number;
}

interface EditOrderLine {
  sku: string;
  product_name: string;
  available_qty: number;
  quantity: number;
  unit_price: number;
}

interface BiTempAlert {
  id: number;
  temperature: number;
  humidity: number | null;
  locationCode: string;
  locationName: string;
  macAddress: string;
  timestamp: Date;
}

@Component({
  selector: 'app-supervisor',
  standalone: true,
  imports: [
    CommonModule, RouterModule, FormsModule,
    MatIconModule, MatButtonModule, MatTabsModule, MatTableModule,
    MatChipsModule, MatTooltipModule, MatProgressBarModule, MatBadgeModule,
    MatSelectModule, MatFormFieldModule, MatInputModule, MatSnackBarModule,
    ChatbotComponent,
  ],
  templateUrl: './supervisor.component.html',
  styleUrls: ['./supervisor.component.scss'],
})
export class SupervisorComponent implements OnInit, OnDestroy {
  userEmail = signal('');
  userRole = signal('');
  activeTab = signal(0);
  selectedStatus = signal<string>('');

  // ── Órdenes (webhook y manuales) ───────────────────────────────────────────
  readonly MANDATORY_ORDER_LINK_MESSAGE =
    'Es obligatorio seleccionar un número de orden antes de continuar. Todos los pedidos deben estar asociados a una orden.';
  readonly orderStatusOptions: { value: OrderStatus; label: string }[] = [
    { value: 'pending', label: 'Pendiente' },
    { value: 'processing', label: 'En proceso' },
    { value: 'completed', label: 'Finalizada' },
    { value: 'with_issues', label: 'Con inconvenientes' },
    { value: 'delayed', label: 'Demorada' },
    { value: 'cancelled', label: 'Cancelada' },
  ];
  private readonly reasonRequiredOrderStatuses = new Set<string>(['with_issues', 'delayed', 'cancelled']);

  orders = signal<Order[]>([]);
  orderSearch = signal('');
  paidOrders = computed(() => this.orders().filter(o => this.isOrderPaid(o)));
  filteredPaidOrders = computed(() => {
    const q = this.orderSearch().toLowerCase().trim();
    const list = this.paidOrders();
    if (!q) return list;
    return list.filter(o =>
      o.external_order_id.toLowerCase().includes(q) ||
      o.customer_name.toLowerCase().includes(q) ||
      String(o.id).includes(q)
    );
  });
  openOrdersForLinking = computed(() =>
    this.paidOrders().filter(o => {
      const st = this.normalizeOrderStatusForSelect(o.status);
      return st !== 'completed' && st !== 'cancelled';
    })
  );
  ordersLoading = signal(false);
  ordersError = signal('');
  expandedOrderId = signal<number | null>(null);

  // Creación rápida de Orden (genera ORD-XXXX automáticamente en backend)
  showCreateOrderForm = signal(false);
  newOrderCustomerName = signal('');
  newOrderCustomerEmail = signal('');
  newOrderSkuSearch = signal('');
  newOrderItems = signal<ManualOrderLine[]>([]);
  creatingManualOrder = signal(false);
  newOrderSkuSearchResults = computed(() => {
    const q = this.newOrderSkuSearch().toLowerCase().trim();
    if (!q) return [];
    return this.products().filter(p =>
      p.sku.toLowerCase().includes(q) || p.product_name.toLowerCase().includes(q)
    ).slice(0, 8);
  });

  // Modal unificado de motivo obligatorio (cambio estado orden / reapertura / cancelación pedido)
  reasonModal = signal<{
    mode: 'order_status' | 'order_reopen' | 'work_order_cancel';
    title: string;
    subtitle: string;
    order?: Order;
    targetStatus?: OrderStatus;
    workOrder?: WorkOrder;
    required: boolean;
  } | null>(null);
  reasonModalText = signal('');
  reasonModalError = signal('');
  reasonModalSubmitting = signal(false);

  // Alerta de vinculación obligatoria de orden (Sección 3.3)
  orderRequiredAlert = signal('');

  // Detalle completo de Pedido (Sección 4)
  selectedWorkOrderDetail = signal<WorkOrder | null>(null);

  // ── Inventario ─────────────────────────────────────────────────────────────
  products = signal<ProductInventory[]>([]);
  productsLoading = signal(false);
  inventorySearch = signal('');
  inventoryStatusFilter = signal<'' | StockStatus>('');
  expandedProductQrId = signal<number | null>(null);

  showAddForm = signal(false);
  addingProduct = signal(false);
  newProduct = signal<{
    sku: string;
    product_name: string;
    stock_quantity: number;
    unit_price: number;
    reorder_point: number;
    warehouse_location: string | null;
    length?: number | null;
    width?: number | null;
    height?: number | null;
    weight?: number | null;
  }>({
    sku: '',
    product_name: '',
    stock_quantity: 0,
    unit_price: 0,
    reorder_point: 10,
    warehouse_location: null,
    length: null,
    width: null,
    height: null,
    weight: null
  });

  filteredProducts = computed(() => {
    const q = this.inventorySearch().toLowerCase().trim();
    const status = this.inventoryStatusFilter();
    return this.products().filter(p => {
      const matchesQuery = !q || p.sku.toLowerCase().includes(q) || p.product_name.toLowerCase().includes(q);
      const matchesStatus = !status || this.getStockStatus(p) === status;
      return matchesQuery && matchesStatus;
    });
  });

  healthyStockCount = computed(() =>
    this.products().filter(p => this.getStockStatus(p) === 'healthy').length
  );

  warningStockCount = computed(() =>
    this.products().filter(p => this.getStockStatus(p) === 'warning').length
  );

  criticalStockCount = computed(() =>
    this.products().filter(p => this.getStockStatus(p) === 'critical').length
  );

  alertStockCount = computed(() =>
    this.criticalStockCount() + this.warningStockCount()
  );

  alertStockProducts = computed(() => {
    const order: Record<StockStatus, number> = { critical: 0, warning: 1, healthy: 2 };
    return this.products()
      .filter(p => this.getStockStatus(p) !== 'healthy')
      .sort((a, b) => {
        const diff = order[this.getStockStatus(a)] - order[this.getStockStatus(b)];
        return diff !== 0 ? diff : a.available_qty - b.available_qty;
      });
  });

  lowStockCount = computed(() => this.criticalStockCount());

  // ── Usuarios y Registro de Actividad / Métricas / Auditoría / Demanda ──────
  users = signal<UserRecord[]>([]);
  usersLoading = signal(false);
  userColumns = ['id', 'email', 'full_name', 'role', 'is_active', 'created_at'];

  readonly stockDeductionReasons = STOCK_DEDUCTION_REASONS;
  readonly activityPeriodOptions: { value: ActivityPeriod; label: string }[] = [
    { value: 'daily', label: 'Diario' },
    { value: 'weekly', label: 'Semanal' },
    { value: 'monthly', label: 'Mensual' },
    { value: 'annual', label: 'Anual' },
  ];
  readonly auditActionOptions: { value: string; label: string }[] = [
    { value: 'all', label: 'Todas las acciones' },
    { value: 'order_created', label: 'Orden creada' },
    { value: 'order_status_updated', label: 'Estado de orden actualizado' },
    { value: 'order_completed', label: 'Orden finalizada' },
    { value: 'order_cancelled', label: 'Orden cancelada' },
    { value: 'order_reopened', label: 'Orden reabierta' },
    { value: 'stock_deduction', label: 'Baja de stock' },
    { value: 'work_order_dispatched', label: 'Pedido completado' },
    { value: 'work_order_created', label: 'Pedido creado' },
    { value: 'work_order_updated', label: 'Pedido actualizado' },
    { value: 'work_order_assigned', label: 'Pedido asignado' },
    { value: 'work_order_cancelled', label: 'Pedido cancelado' },
    { value: 'product_created', label: 'Producto creado' },
    { value: 'product_updated', label: 'Producto editado' },
    { value: 'reception_confirmed', label: 'Recepción confirmada' },
    { value: 'putaway_registered', label: 'Movimiento Putaway' },
    { value: 'layout_updated', label: 'Cambio en Layout' },
    { value: 'export_bi', label: 'Exportación BI' },
    { value: 'session_login', label: 'Inicio de sesión' },
    { value: 'session_logout', label: 'Cierre de sesión' },
  ];

  isSupervisorRole = computed(() => this.userRole() === 'supervisor');

  // Modal Restar stock (Sección 2.2 - 2.4)
  showDeductStockModal = signal(false);
  deductProductId = signal<number | null>(null);
  deductQuantity = signal<number>(1);
  deductReasonCategory = signal<string>('');
  deductReasonDetail = signal<string>('');
  deductConfirmStep = signal<boolean>(false);
  deductSubmitting = signal<boolean>(false);
  deductError = signal<string>('');
  private deductIdempotencyKey = '';

  deductSelectedProduct = computed<ProductInventory | null>(() => {
    const id = this.deductProductId();
    if (id === null) return null;
    return this.products().find(p => p.id === id) ?? null;
  });

  activityOverview = signal<ActivityOverview | null>(null);
  activityLoading = signal(false);
  activityError = signal('');
  activityPeriod = signal<ActivityPeriod>('weekly');
  activitySearch = signal('');
  activityStatusFilter = signal<'' | 'online' | 'offline'>('');
  comparisonMetric = signal<'orders' | 'usage'>('orders');

  // Auditoría (LOG)
  auditLogs = signal<AuditLogEntry[]>([]);
  auditLogsLoading = signal(false);
  auditActionFilter = signal<string>('all');
  auditSearch = signal<string>('');

  // Exportación BI (exclusiva Supervisor)
  showExportMenu = signal(false);
  showInventoryExportMenu = signal(false);
  exportingBi = signal(false);

  selectedActivityUserId = signal<number | null>(null);
  selectedUserDetail = signal<UserActivityDetail | null>(null);
  selectedUserDetailLoading = signal(false);
  selectedUserDetailPeriod = signal<ActivityPeriod>('weekly');

  filteredActivityUsers = computed<UserActivitySummary[]>(() => {
    const overview = this.activityOverview();
    if (!overview) return [];
    const q = this.activitySearch().toLowerCase().trim();
    const st = this.activityStatusFilter();
    return overview.users.filter(u => {
      const matchesQuery =
        !q ||
        u.user_name.toLowerCase().includes(q) ||
        (u.email ?? '').toLowerCase().includes(q) ||
        u.role.toLowerCase().includes(q);
      const matchesStatus =
        !st || (st === 'online' ? u.is_online : !u.is_online);
      return matchesQuery && matchesStatus;
    });
  });

  onlineUsersCount = computed(() =>
    this.activityOverview()?.summary.online_users ??
    this.visibleUsers().filter(u => !!u.is_online).length
  );

  offlineUsersCount = computed(() =>
    this.activityOverview()?.summary.offline_users ??
    Math.max(0, this.visibleUsers().length - this.onlineUsersCount())
  );

  maxOverviewDailySeconds = computed(() => {
    const pts = this.activityOverview()?.daily_activity ?? [];
    return Math.max(1, ...pts.map(p => p.duration_seconds));
  });

  maxComparisonUserSeconds = computed(() => {
    const list = this.activityOverview()?.users ?? [];
    return Math.max(1, ...list.map(u => u.period_duration_seconds || u.total_duration_seconds));
  });

  maxComparisonOrders = computed(() => {
    const list = this.activityOverview()?.users ?? [];
    return Math.max(1, ...list.map(u => u.orders_completed_period));
  });

  maxUserDetailDailySeconds = computed(() => {
    const pts = this.selectedUserDetail()?.daily_activity ?? [];
    return Math.max(1, ...pts.map(p => p.duration_seconds));
  });

  maxDemandTimelineUnits = computed(() => {
    const pts = this.activityOverview()?.product_demand?.timeline ?? [];
    return Math.max(1, ...pts.map(p => p.units_requested));
  });

  maxMostRequestedUnits = computed(() => {
    const items = this.activityOverview()?.product_demand?.most_requested ?? [];
    return Math.max(1, ...items.map(i => i.total_units));
  });

  // ── Pedidos de Bodega (Work Orders) ────────────────────────────────────────
  workOrders = signal<WorkOrder[]>([]);
  workOrdersLoading = signal(false);
  workOrdersError = signal('');
  woStatusFilter = signal<string>('');
  woColumns = [
    'order_number',
    'source_order_code',
    'status',
    'assigned_operario_email',
    'created_by_email',
    'created_at',
    'items_count',
    'dispatched_by_email',
    'dispatched_at',
    'actions',
  ];

  pendingWoCount = computed(() =>
    this.workOrders().filter(wo => wo.status === 'pending' || wo.status === 'por_asignar').length
  );

  // ── Órdenes webhook ────────────────────────────────────────────────────────
  pendingOrderStatuses = signal<Record<number, OrderStatusOption>>({});
  savingOrderStatuses = signal(false);
  pendingOrderStatusCount = computed(() => Object.keys(this.pendingOrderStatuses()).length);

  // ── Recepciones Pendientes ────────────────────────────────────────────────
  receptions = signal<PendingReception[]>([]);
  receptionsLoading = signal(false);
  receptionColumns = ['id', 'sku', 'expected_quantity', 'received_quantity', 'status', 'notes', 'created_at', 'actions'];
  showNewReceptionForm = signal(false);
  newReception = signal({ sku: '', expected_quantity: 0, notes: '' });
  confirmingReception = signal<PendingReception | null>(null);
  confirmQty = signal<number>(0);
  confirmCloseShortage = signal<boolean>(false);
  confirmNotes = signal<string>('');
  editingReception = signal<PendingReception | null>(null);
  editReceptionExpected = signal<number>(1);
  editReceptionReceived = signal<number>(0);
  editReceptionNotes = signal<string>('');
  savingReceptionAction = signal<boolean>(false);
  editedPendingReceptionIds = signal<number[]>([]);

  // ── Formulario de nuevo pedido ─────────────────────────────────────────────
  showNewOrderForm = signal(false);
  selectedSourceOrder = signal<{ id: number; code: string; customer_name: string; status: string } | null>(null);
  orderLines = signal<NewOrderLine[]>([]);
  skuSearch = signal('');
  orderLookupRef = signal('');
  loadingOrderLookup = signal(false);
  orderLookupError = signal('');
  orderLookupInsufficient = signal<InsufficientStockItem[]>([]);
  loadedOrderIds = signal<number[]>([]);
  creatingOrder = signal(false);
  selectedOperario = signal<string>('');   // email del operario asignado ('' = sin asignar)
  operarios = signal<Operario[]>([]);      // lista para el selector
  operariosLoading = signal(false);

  skuSearchResults = computed(() => {
    const q = this.skuSearch().toLowerCase().trim();
    if (!q) return [];
    return this.products().filter(p =>
      (p.sku.toLowerCase().includes(q) || p.product_name.toLowerCase().includes(q)) &&
      (p.available_qty > 0)
    ).slice(0, 8);
  });

  // ── Formulario de edición de pedido ────────────────────────────────────────
  editingOrder = signal<WorkOrder | null>(null);
  savingEditOrder = signal(false);
  editOrderError = signal('');
  editSelectedOperario = signal<string>('');
  editSelectedStatus = signal<string>('');
  editOrderLines = signal<EditOrderLine[]>([]);
  editSkuSearch = signal('');

  editSkuSearchResults = computed(() => {
    const q = this.editSkuSearch().toLowerCase().trim();
    if (!q) return [];
    return this.products().filter(p =>
      (p.sku.toLowerCase().includes(q) || p.product_name.toLowerCase().includes(q)) &&
      (p.available_qty > 0 || this.isSkuInEditingOrder(p.sku))
    ).slice(0, 8);
  });

  // ── Formulario de Nueva Recepción ──────────────────────────────────────────
  receptionSkuSearch = signal('');
  receptionSkuSearchResults = computed(() => {
    const q = this.receptionSkuSearch().toLowerCase().trim();
    if (!q) return [];
    return this.products().filter(p =>
      p.sku.toLowerCase().includes(q) || p.product_name.toLowerCase().includes(q)
    ).slice(0, 8);
  });

  selectReceptionSku(product: ProductInventory): void {
    this.newReception.update(r => ({ ...r, sku: product.sku }));
    this.receptionSkuSearch.set('');
  }

  // ── Layout del Almacén (Mesas, Zonas y Estanterías dinámicas) ──────────────
  layoutTables = signal<LayoutLocation[]>([]);
  layoutZones = signal<LayoutZone[]>([]);
  layoutMovements = signal<PutawayMovement[]>([]);
  layoutLoading = signal(false);
  selectedLocationId = signal<number | null>(null);
  expandedTableQrId = signal<number | null>(null);
  tableCodeModeMap = signal<Record<number, 'qr' | 'barcode'>>({});

  selectedTableQr = computed<LayoutLocation | null>(() => {
    const id = this.expandedTableQrId();
    if (!id) return null;
    return this.layoutTables().find(t => t.id === id) ?? null;
  });

  allLayoutLocations = computed(() => [
    ...this.layoutTables(),
    ...this.layoutZones().flatMap(z => z.racks),
  ]);

  selectedLocation = computed<LayoutLocation | null>(() => {
    const id = this.selectedLocationId();
    if (!id) return null;
    return this.allLayoutLocations().find(l => l.id === id) ?? null;
  });

  // Formularios de administración del Layout
  showTableForm = signal(false);
  editingTable = signal<LayoutLocation | null>(null);
  tableFormCode = signal('');
  tableFormName = signal('');

  showZoneForm = signal(false);
  editingZone = signal<LayoutZone | null>(null);
  zoneFormCode = signal('');
  zoneFormName = signal('');
  zoneFormColor = signal('#6366f1');
  zoneFormRacks = signal('');

  rackTargetZone = signal<LayoutZone | null>(null);
  editingRack = signal<LayoutLocation | null>(null);
  rackFormCode = signal('');
  rackFormName = signal('');
  savingLayout = signal(false);

  // Reubicación rápida dentro del detalle de ubicación
  movingItem = signal<LocationItemDetail | null>(null);
  moveDestCode = signal('');
  moveQty = signal(1);
  savingMove = signal(false);

  // ── Telemetría IoT en tiempo real (Cloud Run smartwms-iot) ────────────────
  readonly IOT_TEMP_ALERT_THRESHOLD = 30;
  readonly IOT_STALE_SECONDS = 30;
  iotData = signal<{
    temperature: number | null;
    humidity: number | null;
    impactAlert: boolean;
    lastUpdate: Date | null;
    macAddress: string;
    locationCode: string;
    locationName: string;
  }>({
    temperature: null,
    humidity: null,
    impactAlert: false,
    lastUpdate: null,
    macAddress: '',
    locationCode: '',
    locationName: '',
  });
  iotReadings = signal<IotTelemetryReading[]>([]);
  recentIotReadings = computed(() => this.iotReadings().slice(0, 20));
  iotLoading = signal(false);
  iotConnected = signal(false);
  iotInitialized = signal(false);
  iotError = signal('');
  iotSecondsSinceLastReading = signal<number | null>(null);

  iotSensorOffline = computed(() => {
    if (!this.iotInitialized()) return false;
    if (!this.iotConnected()) return true;
    if (this.iotReadings().length === 0) return true;
    const age = this.iotSecondsSinceLastReading();
    return age !== null && age > this.IOT_STALE_SECONDS;
  });
  iotTempSensorMissing = computed(() =>
    this.iotInitialized() && this.iotConnected() && !this.iotSensorOffline() && this.iotData().temperature === null
  );
  iotHumiditySensorMissing = computed(() =>
    this.iotInitialized() && this.iotConnected() && !this.iotSensorOffline() && this.iotData().humidity === null
  );
  iotMissingHardwareAlert = computed(() =>
    this.iotTempSensorMissing() || this.iotHumiditySensorMissing()
  );
  iotTempAlert = computed(() => {
    const t = this.iotData().temperature;
    return !this.iotSensorOffline() && t !== null && t >= this.IOT_TEMP_ALERT_THRESHOLD;
  });
  iotHasAnyAlert = computed(() =>
    this.iotSensorOffline() ||
    this.iotMissingHardwareAlert() ||
    this.iotTempAlert() ||
    this.iotData().impactAlert
  );

  private lastAlertedTempReadingId: number | null = null;
  private lastAlertedMotionReadingId: number | null = null;
  private lastAlertedMissingReadingId: number | null = null;
  private offlineAlertSent = false;

  // ── Métricas BI ────────────────────────────────────────────────────────────
  leadTimeAvg = signal(2.3);
  biTempAlerts = signal<BiTempAlert[]>([]);
  private dismissedBiTempAlertIds = new Set<number>();
  biTempAlertCount = computed(() => this.biTempAlerts().length);
  biTempAlertMax = computed(() => {
    const list = this.biTempAlerts();
    return list.length ? Math.max(...list.map(a => a.temperature)) : null;
  });
  biLatestReadingId = computed(() => this.iotReadings()[0]?.id ?? null);
  biClearableTempAlertsCount = computed(() => {
    const activeId = this.iotTempAlert() ? this.biLatestReadingId() : null;
    return this.biTempAlerts().filter(a => a.id !== activeId).length;
  });

  readonly AUTO_REFRESH_MS = 1000;

  private pollSub?: Subscription;
  private woPollSub?: Subscription;
  private inventoryPollSub?: Subscription;
  private receptionsPollSub?: Subscription;
  private operariosPollSub?: Subscription;
  private usersPollSub?: Subscription;
  private activityPollSub?: Subscription;
  private auditPollSub?: Subscription;
  private layoutPollSub?: Subscription;
  private iotPollSub?: Subscription;

  constructor(
    private authService: AuthService,
    private ordersService: OrdersService,
    private inventoryService: InventoryService,
    private usersService: UsersService,
    private activityService: ActivityService,
    private workOrdersService: WorkOrdersService,
    private layoutService: LayoutService,
    private iotService: IotService,
    private snackBar: MatSnackBar,
  ) { }

  private isPageVisible(): boolean {
    return typeof document === 'undefined' || !document.hidden;
  }

  private setSignalIfChanged<T>(target: { (): T; set(val: T): void }, nextValue: T): void {
    if (JSON.stringify(target()) !== JSON.stringify(nextValue)) {
      target.set(nextValue);
    }
  }

  ngOnInit(): void {
    this.userEmail.set(this.authService.getEmail() ?? '');
    this.userRole.set(this.authService.getRole() ?? '');

    this.loadOrders();
    this.loadInventory();
    this.loadUsers();
    this.loadActivityOverview();
    this.loadWorkOrders();
    this.loadReceptions();
    this.loadOperarios();
    this.loadLayout();
    this.startIoTPolling();

    const tick$ = interval(this.AUTO_REFRESH_MS).pipe(
      filter(() => this.isPageVisible())
    );

    // Tab 0 (Órdenes): actualización automática cada 1 s
    this.pollSub = tick$.pipe(
      exhaustMap(() =>
        this.ordersService.getOrders(this.selectedStatus() || undefined).pipe(
          catchError(() => of(null))
        )
      )
    ).subscribe({
      next: orders => {
        if (orders) this.setSignalIfChanged(this.orders, orders);
      },
    });

    // Tab 6 (Pedidos de Bodega): actualización automática cada 1 s
    this.woPollSub = tick$.pipe(
      exhaustMap(() =>
        this.workOrdersService.getWorkOrders(this.woStatusFilter() || undefined).pipe(
          catchError(() => of(null))
        )
      )
    ).subscribe({
      next: wos => {
        if (wos) this.setSignalIfChanged(this.workOrders, wos);
      },
    });

    // Operarios asignables (usados en Pedidos): actualización automática cada 1 s
    this.operariosPollSub = tick$.pipe(
      exhaustMap(() =>
        this.workOrdersService.getOperarios().pipe(
          catchError(() => of(null))
        )
      )
    ).subscribe({
      next: ops => {
        if (ops) this.setSignalIfChanged(this.operarios, ops);
      },
    });

    // Tab 1 (Inventario) y métricas de stock en Tab 4 (BI): actualización automática cada 1 s
    this.inventoryPollSub = tick$.pipe(
      exhaustMap(() =>
        this.inventoryService.getProducts().pipe(
          catchError(() => of(null))
        )
      )
    ).subscribe({
      next: products => {
        if (products) this.setSignalIfChanged(this.products, products);
      },
    });

    // Tab 7 (Recepciones): actualización automática cada 1 s
    this.receptionsPollSub = tick$.pipe(
      exhaustMap(() =>
        this.inventoryService.getReceptions().pipe(
          catchError(() => of(null))
        )
      )
    ).subscribe({
      next: recs => {
        if (recs) this.setSignalIfChanged(this.receptions, recs);
      },
    });

    // Tab 2 (Usuarios) y BI: actualización automática cada 1 s
    this.usersPollSub = tick$.pipe(
      exhaustMap(() =>
        this.usersService.getUsers().pipe(
          catchError(() => of(null))
        )
      )
    ).subscribe({
      next: users => {
        if (users) this.setSignalIfChanged(this.users, users);
      },
    });

    // Tab 2 (Métricas de Actividad / Auditoría) y Tab 4 (BI): actualización automática cada 1 s
    this.activityPollSub = tick$.pipe(
      exhaustMap(() =>
        this.activityService.getOverview(this.activityPeriod()).pipe(
          catchError(() => of(null))
        )
      )
    ).subscribe({
      next: overview => {
        if (!overview) return;
        this.setSignalIfChanged(this.activityOverview, overview);
        if (this.auditActionFilter() === 'all' && !this.auditSearch().trim()) {
          this.setSignalIfChanged(this.auditLogs, overview.recent_audit_logs ?? []);
        }
        const selId = this.selectedActivityUserId();
        if (selId !== null && this.activeTab() === 2) {
          this.refreshSelectedUserDetailSilent(selId);
        }
      },
    });

    // Tab 2 (Auditoría filtrada): actualización automática cada 1 s cuando hay filtros activos
    this.auditPollSub = tick$.pipe(
      filter(() => this.activeTab() === 2 && (this.auditActionFilter() !== 'all' || !!this.auditSearch().trim())),
      exhaustMap(() =>
        this.activityService.getAuditLogs({
          period: this.activityPeriod(),
          actionType: this.auditActionFilter(),
          search: this.auditSearch(),
          limit: 150,
        }).pipe(catchError(() => of(null)))
      )
    ).subscribe({
      next: rows => {
        if (rows) this.setSignalIfChanged(this.auditLogs, rows);
      },
    });

    // Tab 3 (Layout): actualización automática cada 1 s para reflejar movimientos Putaway en tiempo real
    this.layoutPollSub = tick$.pipe(
      exhaustMap(() =>
        this.layoutService.getLayout().pipe(
          catchError(() => of(null))
        )
      )
    ).subscribe({
      next: data => {
        if (!data) return;
        this.setSignalIfChanged(this.layoutTables, data.tables);
        this.setSignalIfChanged(this.layoutZones, data.zones);
        this.setSignalIfChanged(this.layoutMovements, data.movements);
      },
    });
  }

  ngOnDestroy(): void {
    this.pollSub?.unsubscribe();
    this.woPollSub?.unsubscribe();
    this.inventoryPollSub?.unsubscribe();
    this.receptionsPollSub?.unsubscribe();
    this.operariosPollSub?.unsubscribe();
    this.usersPollSub?.unsubscribe();
    this.activityPollSub?.unsubscribe();
    this.auditPollSub?.unsubscribe();
    this.layoutPollSub?.unsubscribe();
    this.iotPollSub?.unsubscribe();
  }

  // ── Órdenes webhook ────────────────────────────────────────────────────────
  loadOrders(): void {
    this.ordersLoading.set(true);
    this.ordersError.set('');
    this.ordersService.getOrders(this.selectedStatus() || undefined).subscribe({
      next: orders => { this.orders.set(orders); this.ordersLoading.set(false); },
      error: () => { this.ordersError.set('No se pudieron cargar las órdenes.'); this.ordersLoading.set(false); },
    });
  }

  onStatusFilter(): void { this.loadOrders(); }

  toggleOrderExpand(order: Order): void {
    this.expandedOrderId.update(cur => cur === order.id ? null : order.id);
  }

  normalizeOrderStatusForSelect(status: string): OrderStatusOption {
    const s = (status || '').toLowerCase().trim();
    if (s === 'processing' || s === 'en_proceso' || s === 'in_progress') return 'processing';
    if (s === 'completed' || s === 'finalizada' || s === 'dispatched') return 'completed';
    if (s === 'with_issues' || s === 'con_inconvenientes' || s === 'rejected' || s === 'failed') return 'with_issues';
    if (s === 'delayed' || s === 'demorada') return 'delayed';
    if (s === 'cancelled' || s === 'canceled' || s === 'cancelada') return 'cancelled';
    return 'pending';
  }

  getDraftOrderStatus(order: Order): OrderStatusOption {
    return this.pendingOrderStatuses()[order.id] ?? this.normalizeOrderStatusForSelect(order.status);
  }

  hasPendingOrderStatus(order: Order): boolean {
    const draft = this.pendingOrderStatuses()[order.id];
    return !!draft && draft !== this.normalizeOrderStatusForSelect(order.status);
  }

  onOrderStatusChange(order: Order, event: Event): void {
    const selectEl = event.target as HTMLSelectElement;
    const newStatus = selectEl.value as OrderStatusOption;
    const current = this.normalizeOrderStatusForSelect(order.status);

    this.pendingOrderStatuses.update(map => {
      const next = { ...map };
      if (!newStatus || newStatus === current) {
        delete next[order.id];
      } else {
        next[order.id] = newStatus;
      }
      return next;
    });
  }

  discardOrderStatusChange(order: Order): void {
    this.pendingOrderStatuses.update(map => {
      const next = { ...map };
      delete next[order.id];
      return next;
    });
  }

  confirmSingleOrderStatus(order: Order): void {
    const newStatus = this.pendingOrderStatuses()[order.id];
    if (!newStatus || newStatus === this.normalizeOrderStatusForSelect(order.status)) return;

    if (this.reasonRequiredOrderStatuses.has(newStatus)) {
      this.reasonModalText.set('');
      this.reasonModalError.set('');
      this.reasonModalSubmitting.set(false);
      this.reasonModal.set({
        mode: 'order_status',
        title: `Cambiar estado de ${order.external_order_id} a "${this.getOrderStatusLabel(newStatus)}"`,
        subtitle: `Cliente: ${order.customer_name}. Debes ingresar un motivo obligatorio para registrar esta transición en auditoría.`,
        order,
        targetStatus: newStatus,
        required: true,
      });
      return;
    }

    this.executeOrderStatusUpdate(order, newStatus, null);
  }

  private executeOrderStatusUpdate(order: Order, newStatus: OrderStatusOption, reason: string | null): void {
    this.savingOrderStatuses.set(true);
    this.reasonModalSubmitting.set(true);
    this.ordersService.updateOrderStatus(order.id, newStatus, reason).subscribe({
      next: updated => {
        this.orders.update(list => list.map(o => o.id === updated.id ? updated : o));
        this.discardOrderStatusChange(order);
        this.savingOrderStatuses.set(false);
        this.reasonModalSubmitting.set(false);
        this.reasonModal.set(null);
        this.snackBar.open(
          `✅ Orden ${updated.external_order_id} actualizada a "${this.getOrderStatusLabel(updated.status)}"`,
          'OK',
          { duration: 3500 }
        );
        this.loadAuditLogs();
      },
      error: err => {
        this.savingOrderStatuses.set(false);
        this.reasonModalSubmitting.set(false);
        const msg = err.error?.detail ?? 'No se pudo actualizar el estado de la orden.';
        if (this.reasonModal()) {
          this.reasonModalError.set(msg);
        }
        this.snackBar.open(`❌ ${msg}`, 'Cerrar', { duration: 5000 });
      },
    });
  }

  confirmAllOrderStatuses(): void {
    const drafts = this.pendingOrderStatuses();
    const entries = Object.entries(drafts);
    if (entries.length === 0) {
      this.snackBar.open('No hay cambios de estado pendientes por confirmar.', 'OK', { duration: 2500 });
      return;
    }

    const calls = entries
      .map(([idStr, status]) => ({ id: Number(idStr), status }))
      .filter(({ id, status }) => {
        const order = this.orders().find(o => o.id === id);
        return order && status !== this.normalizeOrderStatusForSelect(order.status);
      });

    if (calls.length === 0) {
      this.pendingOrderStatuses.set({});
      return;
    }

    const needsReason = calls.find(c => this.reasonRequiredOrderStatuses.has(c.status));
    if (needsReason) {
      const targetOrder = this.orders().find(o => o.id === needsReason.id);
      if (targetOrder) {
        this.confirmSingleOrderStatus(targetOrder);
        return;
      }
    }

    this.savingOrderStatuses.set(true);
    forkJoin(calls.map(c => this.ordersService.updateOrderStatus(c.id, c.status))).subscribe({
      next: updatedList => {
        const updatedMap = new Map(updatedList.map(u => [u.id, u]));
        this.orders.update(list => list.map(o => updatedMap.get(o.id) ?? o));
        this.pendingOrderStatuses.set({});
        this.savingOrderStatuses.set(false);
        this.snackBar.open(
          `✅ ${updatedList.length} estado(s) de orden confirmados correctamente`,
          'OK',
          { duration: 3500 }
        );
        this.loadAuditLogs();
      },
      error: err => {
        this.savingOrderStatuses.set(false);
        const msg = err.error?.detail ?? 'Error al confirmar los estados de las órdenes.';
        this.snackBar.open(`❌ ${msg}`, 'Cerrar', { duration: 4500 });
      },
    });
  }

  openReopenOrderModal(order: Order, event?: Event): void {
    event?.stopPropagation();
    this.reasonModalText.set('');
    this.reasonModalError.set('');
    this.reasonModalSubmitting.set(false);
    this.reasonModal.set({
      mode: 'order_reopen',
      title: `Reabrir orden ${order.external_order_id}`,
      subtitle: `La orden está actualmente en estado "${this.getOrderStatusLabel(order.status)}". Ingresa el motivo autorizado para reabrirla.`,
      order,
      required: true,
    });
  }

  closeReasonModal(): void {
    if (this.reasonModalSubmitting()) return;
    this.reasonModal.set(null);
    this.reasonModalError.set('');
  }

  submitReasonModal(): void {
    const modal = this.reasonModal();
    if (!modal || this.reasonModalSubmitting()) return;
    const reason = this.reasonModalText().trim();
    if (modal.required && !reason) {
      this.reasonModalError.set('Debes ingresar un motivo obligatorio para continuar.');
      return;
    }
    this.reasonModalError.set('');

    if (modal.mode === 'order_status' && modal.order && modal.targetStatus) {
      this.executeOrderStatusUpdate(modal.order, modal.targetStatus, reason);
      return;
    }

    if (modal.mode === 'order_reopen' && modal.order) {
      this.reasonModalSubmitting.set(true);
      this.ordersService.reopenOrder(modal.order.id, reason).subscribe({
        next: updated => {
          this.orders.update(list => list.map(o => o.id === updated.id ? updated : o));
          this.reasonModalSubmitting.set(false);
          this.reasonModal.set(null);
          this.snackBar.open(
            `✅ Orden ${updated.external_order_id} reabierta (${this.getOrderStatusLabel(updated.status)})`,
            'OK',
            { duration: 4000 }
          );
          this.loadAuditLogs();
        },
        error: err => {
          this.reasonModalSubmitting.set(false);
          const msg = err.error?.detail ?? 'No se pudo reabrir la orden.';
          this.reasonModalError.set(msg);
        },
      });
      return;
    }

    if (modal.mode === 'work_order_cancel' && modal.workOrder) {
      const wo = modal.workOrder;
      this.reasonModalSubmitting.set(true);
      this.workOrdersService.cancel(wo.id, reason || null).subscribe({
        next: updated => {
          this.workOrders.update(wos => wos.map(w => w.id === updated.id ? updated : w));
          if (this.selectedWorkOrderDetail()?.id === updated.id) {
            this.selectedWorkOrderDetail.set(updated);
          }
          this.reasonModalSubmitting.set(false);
          this.reasonModal.set(null);
          this.snackBar.open(
            `✅ Pedido ${updated.order_number} cancelado correctamente. Reserva liberada y orden sincronizada.`,
            'OK',
            { duration: 4500 }
          );
          this.loadInventory();
          this.loadOrders();
          this.loadAuditLogs();
        },
        error: err => {
          this.reasonModalSubmitting.set(false);
          const msg = err.error?.detail ?? 'Error al cancelar pedido';
          this.reasonModalError.set(msg);
          this.snackBar.open(`❌ ${msg}`, 'Cerrar', { duration: 5000 });
        },
      });
    }
  }

  // ── Navegación entre Órdenes y Pedidos (Secciones 2.1 y 4) ─────────────────
  navigateToCreateWorkOrderFromOrder(order: Order, event?: Event): void {
    event?.stopPropagation();
    const st = this.normalizeOrderStatusForSelect(order.status);
    if (st === 'cancelled' || st === 'completed') {
      this.snackBar.open(
        `⚠️ La orden ${order.external_order_id} está "${this.getOrderStatusLabel(order.status)}". Reábrela antes de generar nuevos pedidos.`,
        'Entendido',
        { duration: 5000 }
      );
      return;
    }
    this.activeTab.set(6);
    this.openNewOrderForm(order.external_order_id);
  }

  navigateToOrderFromWorkOrder(wo: WorkOrder, event?: Event): void {
    event?.stopPropagation();
    this.navigateToOrderByCode(wo.source_order_id, wo.source_order_code);
  }

  navigateToOrderByCode(orderId?: number | null, orderCode?: string | null): void {
    if (!orderId && !orderCode) return;
    this.selectedWorkOrderDetail.set(null);
    this.activeTab.set(0);
    this.selectedStatus.set('');
    this.orderSearch.set('');

    const existing = this.orders().find(
      o => (orderId && o.id === orderId) || (orderCode && o.external_order_id.toUpperCase() === orderCode.toUpperCase())
    );
    if (existing) {
      this.expandedOrderId.set(existing.id);
      this.ordersService.getOrder(existing.id).subscribe({
        next: fresh => this.orders.update(list => list.map(o => o.id === fresh.id ? fresh : o)),
      });
      return;
    }

    if (orderId) {
      this.ordersService.getOrder(orderId).subscribe({
        next: fresh => {
          this.orders.update(list => [fresh, ...list.filter(o => o.id !== fresh.id)]);
          this.expandedOrderId.set(fresh.id);
        },
        error: () => this.loadOrders(),
      });
    } else {
      this.loadOrders();
    }
  }

  navigateToWorkOrderFromOrder(brief: OrderWorkOrderBrief, event?: Event): void {
    event?.stopPropagation();
    this.activeTab.set(6);
    const found = this.workOrders().find(w => w.id === brief.id);
    if (found) {
      this.openWorkOrderDetail(found);
      return;
    }
    this.workOrdersService.getWorkOrder(brief.id).subscribe({
      next: wo => {
        this.workOrders.update(list => [wo, ...list.filter(w => w.id !== wo.id)]);
        this.openWorkOrderDetail(wo);
      },
      error: () => this.loadWorkOrders(),
    });
  }

  openWorkOrderDetail(wo: WorkOrder, event?: Event): void {
    event?.stopPropagation();
    this.selectedWorkOrderDetail.set(wo);
    this.workOrdersService.getWorkOrder(wo.id).subscribe({
      next: fresh => {
        if (this.selectedWorkOrderDetail()?.id === fresh.id) {
          this.selectedWorkOrderDetail.set(fresh);
        }
        this.workOrders.update(list => list.map(w => w.id === fresh.id ? fresh : w));
      },
    });
  }

  closeWorkOrderDetail(): void {
    this.selectedWorkOrderDetail.set(null);
  }

  // ── Creación manual rápida de Orden (genera ORD-XXXX) ──────────────────────
  toggleCreateOrderForm(): void {
    const next = !this.showCreateOrderForm();
    this.showCreateOrderForm.set(next);
    if (next) {
      this.newOrderCustomerName.set('');
      this.newOrderCustomerEmail.set('');
      this.newOrderSkuSearch.set('');
      this.newOrderItems.set([]);
      if (this.products().length === 0) this.loadInventory();
    }
  }

  addManualOrderLine(product: ProductInventory): void {
    const existing = this.newOrderItems().find(i => i.sku === product.sku);
    if (existing) {
      this.newOrderItems.update(list =>
        list.map(i => i.sku === product.sku ? { ...i, quantity: i.quantity + 1 } : i)
      );
    } else {
      this.newOrderItems.update(list => [
        ...list,
        {
          sku: product.sku,
          product_name: product.product_name,
          quantity: 1,
          unit_price: Number(product.unit_price) || 0,
        },
      ]);
    }
    this.newOrderSkuSearch.set('');
  }

  updateManualOrderLineQty(sku: string, qty: number): void {
    this.newOrderItems.update(list =>
      list.map(i => i.sku === sku ? { ...i, quantity: Math.max(1, Math.floor(qty || 1)) } : i)
    );
  }

  removeManualOrderLine(sku: string): void {
    this.newOrderItems.update(list => list.filter(i => i.sku !== sku));
  }

  submitManualOrder(): void {
    const customerName = this.newOrderCustomerName().trim();
    const items = this.newOrderItems();
    if (!customerName) {
      this.snackBar.open('Ingresa el nombre del cliente para crear la orden.', 'OK', { duration: 3000 });
      return;
    }
    if (items.length === 0) {
      this.snackBar.open('Agrega al menos un producto a la orden.', 'OK', { duration: 3000 });
      return;
    }
    this.creatingManualOrder.set(true);
    this.ordersService.createOrder({
      customer_name: customerName,
      customer_email: this.newOrderCustomerEmail().trim() || undefined,
      items: items.map(i => ({ sku: i.sku, quantity: i.quantity, unit_price: i.unit_price })),
    }).subscribe({
      next: created => {
        this.creatingManualOrder.set(false);
        this.showCreateOrderForm.set(false);
        this.orders.update(list => [created, ...list]);
        this.expandedOrderId.set(created.id);
        this.snackBar.open(
          `✅ Orden ${created.external_order_id} creada en estado "Pendiente"`,
          'OK',
          { duration: 4000 }
        );
        this.loadAuditLogs();
      },
      error: err => {
        this.creatingManualOrder.set(false);
        this.snackBar.open(`❌ ${err.error?.detail ?? 'Error al crear la orden'}`, 'Cerrar', { duration: 4500 });
      },
    });
  }

  productCodeModeMap = signal<Record<number, 'qr' | 'barcode'>>({});
  private barcodeCache = new Map<string, string>();

  toggleProductQr(product: ProductInventory): void {
    this.expandedProductQrId.update(cur => cur === product.id ? null : product.id);
  }

  getProductCodeMode(productId: number): 'qr' | 'barcode' {
    return this.productCodeModeMap()[productId] ?? 'qr';
  }

  toggleProductCodeMode(productId: number): void {
    const nextMode = this.getProductCodeMode(productId) === 'qr' ? 'barcode' : 'qr';
    this.productCodeModeMap.update(prev => ({ ...prev, [productId]: nextMode }));
  }

  getBarcodeDataUri(sku: string): string {
    const clean = (sku || '').trim();
    const cached = this.barcodeCache.get(clean);
    if (cached) return cached;
    const uri = generateCode128SvgDataUri(clean);
    this.barcodeCache.set(clean, uri);
    return uri;
  }

  // ── Inventario ─────────────────────────────────────────────────────────────
  editingProduct = signal<ProductInventory | null>(null);

  loadInventory(): void {
    this.productsLoading.set(true);
    this.inventoryService.getProducts().subscribe({
      next: products => { this.products.set(products); this.productsLoading.set(false); },
      error: () => this.productsLoading.set(false),
    });
  }

  updateNewProduct(field: string, value: string | number): void {
    if (this.editingProduct()) {
      // Sección 2.1: El stock físico es estrictamente de solo lectura al editar un producto
      if (field === 'stock_quantity') return;
      this.editingProduct.update(p => p ? { ...p, [field]: value } : null);
    } else {
      this.newProduct.update(p => ({ ...p, [field]: value }));
    }
  }

  editProduct(p: ProductInventory): void {
    this.editingProduct.set({ ...p });
    this.showAddForm.set(true);
  }

  cancelEdit(): void {
    this.editingProduct.set(null);
    this.showAddForm.set(false);
  }

  createProduct(): void {
    const isEdit = !!this.editingProduct();
    const p = isEdit ? this.editingProduct()! : this.newProduct();
    if (!p.sku.trim() || !p.product_name.trim() || p.unit_price <= 0) {
      this.snackBar.open('Completa SKU, nombre y precio válido.', '', { duration: 3000 });
      return;
    }
    this.addingProduct.set(true);

    if (isEdit) {
      const editProd = this.editingProduct()!;
      // Nunca enviar stock_quantity en PUT (solo lectura)
      const { stock_quantity: _lockedStock, ...editablePayload } = editProd;
      this.inventoryService.updateProduct(editProd.id, editablePayload).subscribe({
        next: updated => {
          this.products.update(list => list.map(item => {
            if (item.id !== updated.id) return item;
            const available = Math.max(0, updated.stock_quantity - item.reserved_qty);
            const merged = { ...updated, reserved_qty: item.reserved_qty, available_qty: available };
            return { ...merged, stock_status: resolveStockStatus(merged), is_low_stock: resolveStockStatus(merged) === 'critical' };
          }));
          this.cancelEdit();
          this.addingProduct.set(false);
          this.snackBar.open(`✅ Producto ${updated.sku} actualizado`, '', { duration: 3000 });
        },
        error: err => {
          this.addingProduct.set(false);
          const msg = err.error?.detail ?? 'Error al actualizar el producto';
          this.snackBar.open(msg, 'Cerrar', { duration: 5000 });
        }
      });
    } else {
      this.inventoryService.createProduct(p).subscribe({
        next: created => {
          this.products.update(list => [{ ...created, reserved_qty: 0, available_qty: created.stock_quantity }, ...list]);
          this.showAddForm.set(false);
          this.newProduct.set({ sku: '', product_name: '', stock_quantity: 0, unit_price: 0, reorder_point: 10, warehouse_location: null, length: null, width: null, height: null, weight: null });
          this.addingProduct.set(false);
          this.snackBar.open(`✅ Producto ${created.sku} creado`, '', { duration: 3000 });
        },
        error: err => {
          this.addingProduct.set(false);
          const msg = err.error?.detail ?? 'Error al crear el producto';
          this.snackBar.open(msg, 'Cerrar', { duration: 5000 });
        },
      });
    }
  }

  // ── Modal Restar stock (Secciones 2.2 - 2.4) ───────────────────────────────
  openDeductStockModal(product?: ProductInventory): void {
    const target = product
      ?? this.products().find(p => p.available_qty > 0)
      ?? this.products()[0]
      ?? null;
    this.deductProductId.set(target ? target.id : null);
    this.deductQuantity.set(1);
    this.deductReasonCategory.set('');
    this.deductReasonDetail.set('');
    this.deductConfirmStep.set(false);
    this.deductSubmitting.set(false);
    this.deductError.set('');
    this.deductIdempotencyKey = this.createIdempotencyKey();
    this.showDeductStockModal.set(true);
  }

  closeDeductStockModal(): void {
    if (this.deductSubmitting()) return;
    this.showDeductStockModal.set(false);
    this.deductConfirmStep.set(false);
    this.deductError.set('');
  }

  onDeductProductChange(productId: number | string): void {
    const parsed = Number(productId);
    this.deductProductId.set(Number.isFinite(parsed) && parsed > 0 ? parsed : null);
    this.deductQuantity.set(1);
    this.deductConfirmStep.set(false);
    this.deductError.set('');
  }

  validateDeductStockForm(): string | null {
    const prod = this.deductSelectedProduct();
    if (!prod) return 'Debes seleccionar un producto del inventario.';
    const qty = Number(this.deductQuantity());
    if (!Number.isInteger(qty) || qty <= 0) {
      return 'La cantidad a retirar debe ser un número entero mayor a cero.';
    }
    if (qty > prod.available_qty) {
      return `No puedes retirar ${qty} unidad(es). Disponible para retiro: ${prod.available_qty} (stock físico: ${prod.stock_quantity}, reservado: ${prod.reserved_qty}).`;
    }
    const reasonCat = this.deductReasonCategory().trim();
    if (!reasonCat) {
      return 'El motivo de la disminución es obligatorio.';
    }
    if (reasonCat === 'Retiro por otro motivo' && !this.deductReasonDetail().trim()) {
      return 'Debes especificar el motivo personalizado antes de confirmar.';
    }
    return null;
  }

  proceedDeductConfirmation(): void {
    const err = this.validateDeductStockForm();
    if (err) {
      this.deductError.set(err);
      return;
    }
    this.deductError.set('');
    this.deductConfirmStep.set(true);
  }

  confirmDeductStock(): void {
    if (this.deductSubmitting()) return;
    const err = this.validateDeductStockForm();
    if (err) {
      this.deductError.set(err);
      this.deductConfirmStep.set(false);
      return;
    }
    const prod = this.deductSelectedProduct()!;
    this.deductSubmitting.set(true);
    this.deductError.set('');

    this.inventoryService.deductStock(prod.id, {
      quantity: Number(this.deductQuantity()),
      reason_category: this.deductReasonCategory().trim(),
      reason_detail: this.deductReasonDetail().trim() || null,
      idempotency_key: this.deductIdempotencyKey,
    }).subscribe({
      next: res => {
        this.products.update(list => list.map(item => item.id === res.product.id ? res.product : item));
        if (this.editingProduct()?.id === res.product.id) {
          this.editingProduct.set({ ...res.product });
        }
        this.deductSubmitting.set(false);
        this.showDeductStockModal.set(false);
        this.deductConfirmStep.set(false);
        this.snackBar.open(`✅ ${res.message}`, 'OK', { duration: 5500 });
        this.loadActivityOverview();
      },
      error: httpErr => {
        this.deductSubmitting.set(false);
        this.deductConfirmStep.set(false);
        this.deductError.set(httpErr?.error?.detail ?? 'Error al registrar la disminución de stock.');
      },
    });
  }

  private createIdempotencyKey(): string {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return `deduct-${crypto.randomUUID()}`;
    }
    return `deduct-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  }

  deleteProduct(id: number, sku: string): void {
    if (!confirm(`¿Eliminar el producto ${sku}? Esta acción no se puede deshacer.`)) return;
    this.inventoryService.deleteProduct(id).subscribe({
      next: () => {
        this.products.update(list => list.filter(p => p.id !== id));
        this.snackBar.open(`✅ Producto ${sku} eliminado`, 'OK', { duration: 3000 });
        this.loadLayout();
        this.loadAuditLogs();
      },
      error: err => {
        const msg = err?.error?.detail ?? 'Error al eliminar el producto.';
        this.snackBar.open(`❌ ${msg}`, 'Cerrar', { duration: 5000 });
      },
    });
  }

  // ── Usuarios ───────────────────────────────────────────────────────────────
  visibleUsers = computed(() => {
    const role = this.userRole();
    const list = this.users();
    if (role === 'admin') return list;
    return list.filter(u => u.role !== 'admin');
  });

  loadUsers(): void {
    this.usersLoading.set(true);
    this.usersService.getUsers().subscribe({
      next: users => { this.users.set(users); this.usersLoading.set(false); },
      error: () => this.usersLoading.set(false),
    });
  }

  getUserDisplayName(u: UserRecord): string {
    return (u.full_name || '').trim() || u.username || u.email || 'Usuario';
  }

  getUserLastConnection(u: UserRecord): string | null {
    return u.last_seen_at || u.last_login_at || null;
  }

  // ── Actividad, Productividad, Auditoría, Demanda y Exportación BI ──────────
  loadActivityOverview(): void {
    this.activityLoading.set(true);
    this.activityError.set('');
    this.activityService.getOverview(this.activityPeriod()).subscribe({
      next: data => {
        this.activityOverview.set(data);
        this.activityLoading.set(false);
        if (this.auditActionFilter() === 'all' && !this.auditSearch().trim()) {
          this.auditLogs.set(data.recent_audit_logs ?? []);
        } else {
          this.loadAuditLogs();
        }
        const selId = this.selectedActivityUserId();
        if (selId !== null) {
          this.refreshSelectedUserDetailSilent(selId);
        }
      },
      error: err => {
        this.activityLoading.set(false);
        this.activityError.set(err.error?.detail ?? 'No se pudieron cargar las métricas de actividad.');
      },
    });
  }

  onActivityPeriodChange(period: ActivityPeriod): void {
    this.activityPeriod.set(period);
    this.selectedUserDetailPeriod.set(period);
    this.loadActivityOverview();
    this.loadAuditLogs();
  }

  getActivityPeriodLabel(period: ActivityPeriod | string): string {
    const found = this.activityPeriodOptions.find(p => p.value === period);
    return found ? found.label : 'Semanal';
  }

  loadAuditLogs(): void {
    this.auditLogsLoading.set(true);
    this.activityService.getAuditLogs({
      period: this.activityPeriod(),
      actionType: this.auditActionFilter(),
      search: this.auditSearch(),
      limit: 150,
    }).subscribe({
      next: rows => {
        this.auditLogs.set(rows);
        this.auditLogsLoading.set(false);
      },
      error: () => this.auditLogsLoading.set(false),
    });
  }

  onAuditFilterChange(): void {
    this.loadAuditLogs();
  }

  getAuditBadgeClass(actionType: string): string {
    switch (actionType) {
      case 'stock_deduction':
      case 'work_order_cancelled':
      case 'order_cancelled':
      case 'product_deleted':
      case 'reception_cancelled':
        return 'chip-danger';
      case 'work_order_dispatched':
      case 'order_completed':
      case 'reception_confirmed':
      case 'product_created':
        return 'chip-success';
      case 'product_updated':
      case 'work_order_updated':
      case 'order_status_updated':
      case 'order_reopened':
      case 'layout_updated':
        return 'chip-warning';
      case 'export_bi':
      case 'order_created':
        return 'chip-primary';
      default:
        return 'chip-info';
    }
  }

  getDemandTrendLabel(item: ProductDemandItem): string {
    if (item.trend === 'new') return 'Nuevo';
    if (item.trend === 'up') return `+${item.evolution_percent}%`;
    if (item.trend === 'down') return `${item.evolution_percent}%`;
    return '0%';
  }

  getDemandTrendClass(trend: ProductDemandItem['trend']): string {
    if (trend === 'up') return 'chip-success';
    if (trend === 'down') return 'chip-danger';
    if (trend === 'new') return 'chip-primary';
    return 'chip-muted';
  }

  exportBiReport(format: ExportFormat, dataset: ExportDataset = 'all'): void {
    if (!this.isSupervisorRole()) {
      this.snackBar.open('⛔ Exportación exclusiva para usuarios con rol Supervisor.', 'Cerrar', { duration: 4000 });
      return;
    }
    if (this.exportingBi()) return;
    this.exportingBi.set(true);
    this.showExportMenu.set(false);
    this.showInventoryExportMenu.set(false);

    this.activityService.exportReport(format, this.activityPeriod(), dataset).subscribe({
      next: resp => {
        this.exportingBi.set(false);
        const blob = resp.body;
        if (!blob) {
          this.snackBar.open('El servidor devolvió un archivo vacío.', 'Cerrar', { duration: 4000 });
          return;
        }
        const disposition = resp.headers.get('content-disposition') ?? '';
        const match = disposition.match(/filename="?([^"]+)"?/i);
        const ext = format === 'xlsx' ? 'xlsx' : (dataset === 'all' ? 'zip' : 'csv');
        const filename = match?.[1] ?? `SmartWMS_BI_${this.activityPeriod()}_${dataset}.${ext}`;

        const url = window.URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        window.URL.revokeObjectURL(url);

        this.snackBar.open(`✅ Reporte descargado: ${filename}`, 'OK', { duration: 4000 });
        this.loadAuditLogs();
      },
      error: err => {
        this.exportingBi.set(false);
        const msg = err?.status === 403
          ? 'Acceso denegado: exportación exclusiva para el rol Supervisor.'
          : 'No se pudo generar el archivo de exportación.';
        this.snackBar.open(`❌ ${msg}`, 'Cerrar', { duration: 5000 });
      },
    });
  }

  selectActivityUser(userId: number): void {
    if (this.selectedActivityUserId() === userId && this.selectedUserDetail()) {
      this.closeActivityUserDetail();
      return;
    }
    this.selectedActivityUserId.set(userId);
    this.selectedUserDetailPeriod.set(this.activityPeriod());
    this.loadUserActivityDetail(userId);
  }

  loadUserActivityDetail(userId: number): void {
    this.selectedUserDetailLoading.set(true);
    this.activityService.getUserDetail(userId, this.selectedUserDetailPeriod(), 50).subscribe({
      next: detail => {
        this.selectedUserDetail.set(detail);
        this.selectedUserDetailLoading.set(false);
      },
      error: err => {
        this.selectedUserDetailLoading.set(false);
        this.snackBar.open(
          err.error?.detail ?? 'No se pudo cargar el historial del usuario.',
          'Cerrar',
          { duration: 4000 }
        );
      },
    });
  }

  private refreshSelectedUserDetailSilent(userId: number): void {
    this.activityService.getUserDetail(userId, this.selectedUserDetailPeriod(), 50).subscribe({
      next: detail => this.setSignalIfChanged(this.selectedUserDetail, detail),
    });
  }

  onUserDetailPeriodChange(period: ActivityPeriod): void {
    this.selectedUserDetailPeriod.set(period);
    const id = this.selectedActivityUserId();
    if (id !== null) {
      this.loadUserActivityDetail(id);
    }
  }

  closeActivityUserDetail(): void {
    this.selectedActivityUserId.set(null);
    this.selectedUserDetail.set(null);
  }

  scrollTableHorizontal(container: HTMLElement | null, delta: number): void {
    if (!container) return;
    container.scrollBy({ left: delta, behavior: 'smooth' });
  }

  formatDuration(seconds: number | null | undefined): string {
    return formatDuration(seconds);
  }

  formatCompactDuration(seconds: number | null | undefined): string {
    return formatCompactDuration(seconds);
  }

  getBarPercent(value: number, max: number): number {
    if (!value || max <= 0) return 0;
    return Math.max(4, Math.min(100, Math.round((value / max) * 100)));
  }

  getSessionStatusLabel(sess: SessionLog): string {
    if (sess.is_online || sess.status === 'active') return 'Conectado';
    if (sess.status === 'timeout' || sess.disconnect_reason === 'inactivity_timeout') {
      return 'Inactividad / Timeout';
    }
    return 'Desconectado';
  }

  getSessionStatusClass(sess: SessionLog): string {
    if (sess.is_online || sess.status === 'active') return 'chip-success';
    if (sess.status === 'timeout' || sess.disconnect_reason === 'inactivity_timeout') {
      return 'chip-warning';
    }
    return 'chip-muted';
  }

  getClientTypeLabel(clientType: string | null | undefined): string {
    const c = (clientType || 'web').toLowerCase();
    if (c === 'mobile') return 'App Móvil';
    if (c === 'web') return 'Web';
    return 'API';
  }

  // ── Work Orders ────────────────────────────────────────────────────────────
  loadWorkOrders(): void {
    this.workOrdersLoading.set(true);
    this.workOrdersError.set('');
    this.workOrdersService.getWorkOrders(this.woStatusFilter() || undefined).subscribe({
      next: wos => { this.workOrders.set(wos); this.workOrdersLoading.set(false); },
      error: () => { this.workOrdersError.set('No se pudieron cargar los pedidos.'); this.workOrdersLoading.set(false); },
    });
  }

  onWoStatusFilter(): void { this.loadWorkOrders(); }

  // ── Formulario de Nuevo Pedido (Vinculación obligatoria a una Orden) ───────
  openNewOrderForm(prefillOrderCode?: string): void {
    this.editingOrder.set(null);
    this.orderLines.set([]);
    this.skuSearch.set('');
    this.orderLookupRef.set(prefillOrderCode?.trim() || '');
    this.orderLookupError.set('');
    this.orderLookupInsufficient.set([]);
    this.loadedOrderIds.set([]);
    this.selectedSourceOrder.set(null);
    this.orderRequiredAlert.set('');
    this.selectedOperario.set('');
    this.showNewOrderForm.set(true);
    // Actualizar inventario, operarios y órdenes disponibles
    this.loadInventory();
    this.loadOperarios();
    if (this.orders().length === 0) this.loadOrders();

    if (prefillOrderCode && prefillOrderCode.trim()) {
      this.loadItemsFromOrder();
    }
  }

  onSelectOrderDropdown(orderCode: string): void {
    if (!orderCode) return;
    this.orderLookupRef.set(orderCode);
    this.loadItemsFromOrder();
  }

  clearSelectedSourceOrder(): void {
    this.selectedSourceOrder.set(null);
    this.loadedOrderIds.set([]);
    this.orderLines.set([]);
    this.orderLookupRef.set('');
    this.orderLookupError.set('');
    this.orderLookupInsufficient.set([]);
  }

  ensureOrderSelectedBeforeAction(): boolean {
    if (this.selectedSourceOrder()) return true;
    this.orderRequiredAlert.set(this.MANDATORY_ORDER_LINK_MESSAGE);
    this.snackBar.open(`⚠️ ${this.MANDATORY_ORDER_LINK_MESSAGE}`, 'Entendido', { duration: 5000 });
    return false;
  }

  dismissOrderRequiredAlert(): void {
    this.orderRequiredAlert.set('');
  }

  loadItemsFromOrder(): void {
    const ref = this.orderLookupRef().trim();
    if (!ref || this.loadingOrderLookup()) {
      if (!ref) {
        this.orderLookupError.set(this.MANDATORY_ORDER_LINK_MESSAGE);
        this.orderRequiredAlert.set(this.MANDATORY_ORDER_LINK_MESSAGE);
        this.orderLookupInsufficient.set([]);
      }
      return;
    }

    this.loadingOrderLookup.set(true);
    this.orderLookupError.set('');
    this.orderLookupInsufficient.set([]);
    this.orderRequiredAlert.set('');

    const currentLinked = this.selectedSourceOrder();
    const switchingOrder = !currentLinked || currentLinked.code.toUpperCase() !== ref.toUpperCase();
    const existingQuantities: Record<string, number> = {};
    if (!switchingOrder) {
      for (const line of this.orderLines()) {
        existingQuantities[line.sku] = line.quantity;
      }
    }

    this.ordersService.prepareWorkOrder(ref, existingQuantities).subscribe({
      next: res => {
        this.loadingOrderLookup.set(false);
        if (currentLinked && currentLinked.id === res.order_id) {
          this.orderLookupError.set(`La orden ${res.external_order_id} ya se encuentra vinculada a este pedido.`);
          return;
        }
        if (!res.ok) {
          this.orderLookupInsufficient.set(res.insufficient_items || []);
          this.orderLookupError.set(res.error_message || 'No se pudo completar pedido por falta de stock.');
          // Aún así la orden existe y está abierta, vincularla si el supervisor desea ajustar productos manualmente
          this.selectedSourceOrder.set({
            id: res.order_id,
            code: res.external_order_id,
            customer_name: res.customer_name,
            status: res.order_status || 'pending',
          });
          this.orderLookupRef.set(res.external_order_id);
          return;
        }

        // Vincular orden seleccionada (un pedido pertenece a una orden única)
        this.selectedSourceOrder.set({
          id: res.order_id,
          code: res.external_order_id,
          customer_name: res.customer_name,
          status: res.order_status || 'pending',
        });
        this.loadedOrderIds.set([res.order_id]);
        this.orderLookupRef.set(res.external_order_id);

        this.orderLines.set(
          res.items.map(item => ({
            sku: item.sku,
            product_name: item.product_name,
            available_qty: item.available_qty,
            quantity: item.quantity,
          }))
        );

        this.snackBar.open(
          `✅ Orden ${res.external_order_id} vinculada y productos cargados (${res.items.length} SKU)`,
          'OK',
          { duration: 3500 }
        );
      },
      error: err => {
        this.loadingOrderLookup.set(false);
        this.orderLookupInsufficient.set([]);
        this.orderLookupError.set(err.error?.detail ?? `No se pudo validar la orden "${ref}".`);
      },
    });
  }

  loadOperarios(): void {
    this.operariosLoading.set(true);
    this.workOrdersService.getOperarios().subscribe({
      next: ops => { this.operarios.set(ops); this.operariosLoading.set(false); },
      error: () => this.operariosLoading.set(false),
    });
  }

  addLineFromProduct(product: ProductInventory): void {
    if (!this.ensureOrderSelectedBeforeAction()) {
      this.skuSearch.set('');
      return;
    }
    if (product.available_qty <= 0) {
      this.snackBar.open(`${product.sku} no tiene stock disponible para agregar al pedido.`, 'Cerrar', { duration: 3000 });
      return;
    }
    const existing = this.orderLines().find(l => l.sku === product.sku);
    if (existing) {
      this.snackBar.open(`${product.sku} ya está en el pedido. Ajusta la cantidad.`, '', { duration: 2500 });
      return;
    }
    const maxQty = product.available_qty;
    this.orderLines.update(lines => [...lines, {
      sku: product.sku,
      product_name: product.product_name,
      available_qty: maxQty,
      quantity: 1,
    }]);
    this.skuSearch.set('');
  }

  updateLineQty(sku: string, qty: number): void {
    this.orderLines.update(lines =>
      lines.map(l => l.sku === sku ? { ...l, quantity: Math.max(1, Math.min(qty, l.available_qty)) } : l)
    );
  }

  removeLine(sku: string): void {
    this.orderLines.update(lines => lines.filter(l => l.sku !== sku));
  }

  confirmNewOrder(): void {
    if (!this.ensureOrderSelectedBeforeAction()) return;
    const linked = this.selectedSourceOrder()!;

    const lines = this.orderLines();
    if (lines.length === 0) {
      this.snackBar.open('Agrega al menos un producto al pedido.', '', { duration: 2500 });
      return;
    }
    const invalid = lines.find(l => l.quantity < 1);
    if (invalid) {
      this.snackBar.open(`Cantidad inválida para ${invalid.sku}.`, '', { duration: 2500 });
      return;
    }

    this.creatingOrder.set(true);
    const op = this.operarios().find(o => o.email === this.selectedOperario());
    const payload = {
      source_order_id: linked.id,
      source_order_code: linked.code,
      items: lines.map(l => ({ sku: l.sku, quantity: l.quantity } as WorkOrderItemIn)),
      assigned_operario_id: op ? op.id : null,
      assigned_operario_email: op ? op.email : null,
    };
    this.workOrdersService.createWorkOrder(payload).subscribe({
      next: wo => {
        this.workOrders.update(wos => [wo, ...wos]);
        this.showNewOrderForm.set(false);
        this.creatingOrder.set(false);
        this.orderLines.set([]);
        this.orderLookupRef.set('');
        this.orderLookupError.set('');
        this.orderLookupInsufficient.set([]);
        this.loadedOrderIds.set([]);
        this.selectedSourceOrder.set(null);
        this.selectedOperario.set('');
        this.snackBar.open(
          `✅ Pedido ${wo.order_number} creado y vinculado a ${wo.source_order_code || linked.code} (${this.getWoStatusLabel(wo.status)})`,
          'OK',
          { duration: 4500 }
        );
        // Recargar inventario, órdenes y auditoría para reflejar vínculo y reservas
        this.loadInventory();
        this.loadOrders();
        this.loadAuditLogs();
      },
      error: err => {
        this.creatingOrder.set(false);
        const msg = err.error?.detail ?? 'Error al crear el pedido';
        if (err.status === 422 && typeof msg === 'string' && msg.includes('obligatorio')) {
          this.orderRequiredAlert.set(msg);
        }
        this.snackBar.open(msg, 'Cerrar', { duration: 6000 });
      },
    });
  }

  cancelWorkOrder(wo: WorkOrder): void {
    if (wo.status === 'dispatched') {
      this.snackBar.open('❌ No se puede cancelar un pedido que ya ha sido despachado.', 'Cerrar', { duration: 4000 });
      return;
    }
    if (wo.status === 'cancelled') {
      this.snackBar.open('⚠️ Este pedido ya se encuentra cancelado.', 'Cerrar', { duration: 3000 });
      return;
    }
    this.reasonModalText.set('');
    this.reasonModalError.set('');
    this.reasonModalSubmitting.set(false);
    this.reasonModal.set({
      mode: 'work_order_cancel',
      title: `Cancelar pedido ${wo.order_number}`,
      subtitle:
        `Orden asociada: ${wo.source_order_code || 'Sin orden histórica'}. ` +
        `Se liberará la reserva de stock, se recalculará el estado de la orden y quedará registrado en auditoría.`,
      workOrder: wo,
      required: false,
    });
  }

  onStatusChange(wo: WorkOrder, event: any): void {
    const targetStatus = event.target.value;
    if (!targetStatus || targetStatus === wo.status) return;

    if (targetStatus === 'cancelled') {
      this.cancelWorkOrder(wo);
      this.loadWorkOrders();
      return;
    }

    this.workOrdersService.updateWorkOrder(wo.id, { status: targetStatus }).subscribe({
      next: updated => {
        this.workOrders.update(wos => wos.map(w => w.id === updated.id ? updated : w));
        this.snackBar.open(
          `✅ Pedido ${wo.order_number} actualizado a estado "${this.getWoStatusLabel(updated.status)}"`,
          'OK',
          { duration: 3500 }
        );
        this.loadInventory();
        this.loadOrders();
        this.loadAuditLogs();
      },
      error: err => {
        const msg = err.error?.detail ?? 'No se pudo actualizar el estado';
        this.snackBar.open(`❌ ${msg}`, 'Cerrar', { duration: 4500 });
        this.loadWorkOrders(); // Revertir selector
      }
    });
  }

  assignWo(wo: WorkOrder, event: any): void {
    const email = event.target.value;
    const op = this.operarios().find(o => o.email === email);
    const op_id = op ? op.id : null;
    const op_email = op ? op.email : null;

    this.workOrdersService.assignWorkOrder(wo.id, op_id, op_email).subscribe({
      next: updated => {
        this.workOrders.update(wos => wos.map(w => w.id === updated.id ? updated : w));
        const statusLabel = this.getWoStatusLabel(updated.status);
        const opMsg = updated.assigned_operario_email ? `asignado a ${updated.assigned_operario_email}` : 'sin asignar';
        this.snackBar.open(`✅ Pedido ${wo.order_number} ${opMsg} (${statusLabel})`, 'OK', { duration: 3000 });
      },
      error: err => {
        const msg = err.error?.detail ?? 'Error al asignar operario';
        this.snackBar.open(`❌ ${msg}`, 'Cerrar', { duration: 4000 });
      }
    });
  }

  // ── Métodos de Edición de Pedidos ──────────────────────────────────────────
  isSkuInEditingOrder(sku: string): boolean {
    return this.editOrderLines().some(l => l.sku === sku);
  }

  openEditOrderForm(wo: WorkOrder): void {
    this.showNewOrderForm.set(false);
    this.editingOrder.set(wo);
    this.editOrderError.set('');
    this.editSelectedOperario.set(wo.assigned_operario_email || '');
    this.editSelectedStatus.set(wo.status);
    this.editSkuSearch.set('');

    this.loadOperarios();
    this.loadInventory();

    const lines: EditOrderLine[] = (wo.items || []).map(item => {
      const prod = this.products().find(p => p.sku === item.sku);
      const available = (prod ? prod.available_qty : 0) + item.quantity;
      const price = item.unit_price ?? (prod ? Number(prod.unit_price) : 0);
      return {
        sku: item.sku,
        product_name: item.product_name || (prod ? prod.product_name : item.sku),
        available_qty: available,
        quantity: item.quantity,
        unit_price: price,
      };
    });
    this.editOrderLines.set(lines);
  }

  cancelEditOrder(): void {
    this.editingOrder.set(null);
    this.editOrderError.set('');
    this.editOrderLines.set([]);
  }

  onEditOperarioChange(email: string): void {
    this.editSelectedOperario.set(email);
    const currentStatus = this.editSelectedStatus();

    // Regla: si estaba por_asignar y se selecciona operario -> pasa a pending
    if ((currentStatus === 'por_asignar' || !currentStatus) && email) {
      this.editSelectedStatus.set('pending');
    }
    // Regla: si estaba pending y se remueve operario -> vuelve a por_asignar
    else if (currentStatus === 'pending' && !email) {
      this.editSelectedStatus.set('por_asignar');
    }
    // Si estaba en otro estado (in_preparation, dispatched, etc.), conservar
  }

  addEditLineFromProduct(product: ProductInventory): void {
    const existing = this.editOrderLines().find(l => l.sku === product.sku);
    if (existing) {
      if (existing.quantity < existing.available_qty) {
        this.updateEditLineQty(product.sku, existing.quantity + 1);
      } else {
        this.snackBar.open(`No hay más stock disponible para ${product.sku}`, '', { duration: 2500 });
      }
    } else {
      if (product.available_qty <= 0) {
        this.snackBar.open(`${product.sku} no tiene stock disponible para agregar.`, 'Cerrar', { duration: 2500 });
        return;
      }
      this.editOrderLines.update(lines => [
        ...lines,
        {
          sku: product.sku,
          product_name: product.product_name,
          available_qty: product.available_qty,
          quantity: 1,
          unit_price: Number(product.unit_price) || 0,
        }
      ]);
    }
    this.editSkuSearch.set('');
  }

  updateEditLineQty(sku: string, qty: number): void {
    this.editOrderLines.update(lines =>
      lines.map(l => {
        if (l.sku !== sku) return l;
        const clamped = Math.max(1, Math.min(qty, l.available_qty));
        return { ...l, quantity: clamped };
      })
    );
  }

  removeEditLine(sku: string): void {
    this.editOrderLines.update(lines => lines.filter(l => l.sku !== sku));
  }

  getEditTotalItems(): number {
    return this.editOrderLines().reduce((sum, l) => sum + l.quantity, 0);
  }

  getEditTotalAmount(): number {
    return this.editOrderLines().reduce((sum, l) => sum + (l.quantity * (l.unit_price || 0)), 0);
  }

  saveEditOrder(): void {
    const wo = this.editingOrder();
    if (!wo) return;

    const lines = this.editOrderLines();
    if (lines.length === 0) {
      this.editOrderError.set('El pedido debe tener al menos un producto.');
      this.snackBar.open('El pedido debe tener al menos un producto.', '', { duration: 3000 });
      return;
    }
    const invalid = lines.find(l => l.quantity < 1);
    if (invalid) {
      this.editOrderError.set(`Cantidad inválida para ${invalid.sku}.`);
      this.snackBar.open(`Cantidad inválida para ${invalid.sku}.`, '', { duration: 3000 });
      return;
    }

    const overStock = lines.find(l => l.quantity > l.available_qty);
    if (overStock) {
      this.editOrderError.set(`Stock insuficiente para ${overStock.sku}: disponible ${overStock.available_qty}, solicitado ${overStock.quantity}.`);
      this.snackBar.open(`Stock insuficiente para ${overStock.sku}.`, '', { duration: 4000 });
      return;
    }

    this.savingEditOrder.set(true);
    this.editOrderError.set('');

    const op = this.operarios().find(o => o.email === this.editSelectedOperario());
    const payload: WorkOrderUpdate = {
      status: this.editSelectedStatus(),
      assigned_operario_id: op ? op.id : null,
      assigned_operario_email: op ? op.email : null,
      items: lines.map(l => ({ sku: l.sku, quantity: l.quantity })),
    };

    this.workOrdersService.updateWorkOrder(wo.id, payload).subscribe({
      next: updated => {
        this.workOrders.update(wos => wos.map(w => w.id === updated.id ? updated : w));
        this.editingOrder.set(null);
        this.savingEditOrder.set(false);
        this.snackBar.open(`✅ Pedido ${updated.order_number} actualizado con éxito`, 'OK', { duration: 4000 });
        this.loadInventory();
        this.loadOrders();
        this.loadAuditLogs();
      },
      error: err => {
        this.savingEditOrder.set(false);
        const msg = err.error?.detail ?? 'Error al actualizar el pedido';
        // Se conserva el formulario y los datos para evitar que se pierdan
        this.editOrderError.set(msg);
        this.snackBar.open(`❌ ${msg}`, 'Cerrar', { duration: 5000 });
      },
    });
  }

  // ── Recepciones ────────────────────────────────────────────────────────────
  loadReceptions(): void {
    this.receptionsLoading.set(true);
    this.inventoryService.getReceptions().subscribe({
      next: recs => { this.receptions.set(recs); this.receptionsLoading.set(false); },
      error: () => this.receptionsLoading.set(false),
    });
  }

  createReception(): void {
    const r = this.newReception();
    if (!r.sku || r.expected_quantity <= 0) {
      this.snackBar.open('SKU y cantidad válida requeridos.', '', { duration: 3000 });
      return;
    }
    this.inventoryService.createReception(r).subscribe({
      next: created => {
        this.receptions.update(list => [created, ...list]);
        this.showNewReceptionForm.set(false);
        this.newReception.set({ sku: '', expected_quantity: 0, notes: '' });
        this.snackBar.open(`Recepción registrada`, 'OK', { duration: 3000 });
        this.loadInventory();
      },
      error: err => this.snackBar.open(err.error?.detail ?? 'Error al crear', 'Cerrar', { duration: 4000 })
    });
  }

  confirmReceptionArrival(rec: PendingReception): void {
    this.editingReception.set(null);
    this.showNewReceptionForm.set(false);
    this.confirmingReception.set(rec);

    if (rec.status === 'pending') {
      const wasEdited =
        rec.received_quantity > 0 ||
        this.editedPendingReceptionIds().includes(rec.id) ||
        !!(rec.notes && rec.notes.trim().length > 0);
      this.confirmQty.set(wasEdited ? rec.received_quantity : rec.expected_quantity);
    } else {
      const remaining = Math.max(0, rec.expected_quantity - rec.received_quantity);
      this.confirmQty.set(remaining);
    }

    this.confirmCloseShortage.set(false);
    this.confirmNotes.set(rec.notes ?? '');
  }

  cancelConfirmReception(): void {
    this.confirmingReception.set(null);
  }

  submitConfirmReception(): void {
    const rec = this.confirmingReception();
    if (!rec) return;
    const qtyNum = Number(this.confirmQty());
    if (isNaN(qtyNum) || qtyNum < 0) {
      this.snackBar.open('Ingresa una cantidad recibida válida (>= 0).', 'Cerrar', { duration: 3000 });
      return;
    }

    this.savingReceptionAction.set(true);
    this.inventoryService
      .confirmReception(rec.id, qtyNum, this.confirmCloseShortage(), this.confirmNotes())
      .subscribe({
        next: updated => {
          this.receptions.update(list => list.map(r => r.id === updated.id ? updated : r));
          this.confirmingReception.set(null);
          this.savingReceptionAction.set(false);
          this.snackBar.open(
            updated.status === 'completed'
              ? `✅ Recepción #${updated.id} completada (${updated.received_quantity}/${updated.expected_quantity})`
              : `📦 Llegada parcial registrada para ${updated.sku} (${updated.received_quantity}/${updated.expected_quantity})`,
            'OK',
            { duration: 3500 }
          );
          this.loadInventory();
          this.loadWorkOrders();
        },
        error: err => {
          this.savingReceptionAction.set(false);
          this.snackBar.open(err.error?.detail ?? 'Error al confirmar recepción', 'Cerrar', { duration: 4000 });
        },
      });
  }

  openEditReception(rec: PendingReception): void {
    this.confirmingReception.set(null);
    this.showNewReceptionForm.set(false);
    this.editingReception.set(rec);
    this.editReceptionExpected.set(rec.expected_quantity);
    this.editReceptionReceived.set(rec.received_quantity);
    this.editReceptionNotes.set(rec.notes ?? '');
  }

  cancelEditReception(): void {
    this.editingReception.set(null);
  }

  submitEditReception(): void {
    const rec = this.editingReception();
    if (!rec) return;
    const expected = Number(this.editReceptionExpected());
    const received = Number(this.editReceptionReceived());
    if (isNaN(expected) || expected <= 0) {
      this.snackBar.open('La cantidad esperada debe ser mayor a 0.', 'Cerrar', { duration: 3000 });
      return;
    }
    if (isNaN(received) || received < 0) {
      this.snackBar.open('La cantidad recibida debe ser 0 o mayor.', 'Cerrar', { duration: 3000 });
      return;
    }

    this.savingReceptionAction.set(true);
    this.inventoryService
      .updateReception(rec.id, {
        expected_quantity: expected,
        received_quantity: received,
        notes: this.editReceptionNotes(),
      })
      .subscribe({
        next: updated => {
          this.receptions.update(list => list.map(r => r.id === updated.id ? updated : r));
          if (rec.status === 'pending') {
            this.editedPendingReceptionIds.update(ids => ids.includes(rec.id) ? ids : [...ids, rec.id]);
          }
          this.editingReception.set(null);
          this.savingReceptionAction.set(false);
          this.snackBar.open(`✅ Recepción #${updated.id} actualizada`, 'OK', { duration: 3500 });
          this.loadInventory();
          this.loadWorkOrders();
        },
        error: err => {
          this.savingReceptionAction.set(false);
          this.snackBar.open(err.error?.detail ?? 'Error al editar recepción', 'Cerrar', { duration: 4000 });
        },
      });
  }

  cancelReception(rec: PendingReception): void {
    const remaining = rec.status === 'pending'
      ? rec.expected_quantity
      : Math.max(0, rec.expected_quantity - rec.received_quantity);
    const ok = confirm(
      `¿Cancelar la recepción #${rec.id} (${rec.sku})?\n\n` +
      `Se liberarán ${remaining} unidad(es) de "por llegar" en el inventario.`
    );
    if (!ok) return;

    this.savingReceptionAction.set(true);
    this.inventoryService.cancelReception(rec.id).subscribe({
      next: updated => {
        this.receptions.update(list => list.map(r => r.id === updated.id ? updated : r));
        if (this.editingReception()?.id === rec.id) this.editingReception.set(null);
        if (this.confirmingReception()?.id === rec.id) this.confirmingReception.set(null);
        this.savingReceptionAction.set(false);
        this.snackBar.open(`❌ Recepción #${updated.id} cancelada`, 'OK', { duration: 3500 });
        this.loadInventory();
      },
      error: err => {
        this.savingReceptionAction.set(false);
        this.snackBar.open(err.error?.detail ?? 'Error al cancelar recepción', 'Cerrar', { duration: 4000 });
      },
    });
  }

  getReceptionStatusLabel(status: string): string {
    const map: Record<string, string> = {
      pending: 'Pendiente',
      partial: 'Parcial',
      completed: 'Completada',
      cancelled: 'Cancelada',
    };
    return map[(status || '').toLowerCase()] ?? status;
  }

  // ── Helpers de UI ──────────────────────────────────────────────────────────
  getOrderStatusClass(status: string): string {
    const s = this.normalizeOrderStatusForSelect(status);
    const map: Record<string, string> = {
      pending: 'chip-info',
      processing: 'chip-warning',
      completed: 'chip-success',
      with_issues: 'chip-danger',
      delayed: 'chip-orange',
      cancelled: 'chip-muted',
    };
    return map[s] ?? 'chip-muted';
  }

  getOrderStatusLabel(status: string): string {
    const s = this.normalizeOrderStatusForSelect(status);
    const map: Record<string, string> = {
      pending: 'Pendiente',
      processing: 'En proceso',
      completed: 'Finalizada',
      with_issues: 'Con inconvenientes',
      delayed: 'Demorada',
      cancelled: 'Cancelada',
    };
    return map[s] ?? status;
  }

  isOrderPaid(order: Order): boolean {
    const ps = (order.payment_status || '').toLowerCase().trim();
    return ps === 'paid' || ps === 'pagado' || ps === 'confirmed';
  }

  getPaymentStatusLabel(order: Order): string {
    return this.isOrderPaid(order) ? 'Pagado' : 'Pago pendiente';
  }

  getPaymentStatusClass(order: Order): string {
    return this.isOrderPaid(order) ? 'chip-success' : 'chip-warning';
  }

  getWoStatusClass(status: string): string {
    const s = (status || '').toLowerCase();
    const map: Record<string, string> = {
      por_asignar: 'chip-info',
      pending: 'chip-warning',
      assigned: 'chip-warning',
      in_preparation: 'chip-primary',
      in_progress: 'chip-primary',
      dispatched: 'chip-success',
      completed: 'chip-success',
      cancelled: 'chip-muted',
      waiting_stock: 'chip-danger',
    };
    return map[s] ?? 'chip-muted';
  }

  getWoStatusLabel(status: string): string {
    const s = (status || '').toLowerCase();
    const map: Record<string, string> = {
      por_asignar: 'Por asignar',
      pending: 'Pendiente',
      assigned: 'Asignado',
      in_preparation: 'En preparación',
      in_progress: 'En proceso',
      dispatched: 'Despachado',
      completed: 'Finalizado',
      cancelled: 'Cancelado',
      waiting_stock: 'Esperando stock',
    };
    return map[s] ?? status;
  }

  getTotalItems(wo: WorkOrder): number {
    if (wo.total_items !== undefined && wo.total_items !== null) return wo.total_items;
    return (wo.items || []).reduce((sum, it) => sum + it.quantity, 0);
  }

  getTotalAmount(wo: WorkOrder): number {
    if (wo.total_amount !== undefined && wo.total_amount !== null) return wo.total_amount;
    return (wo.items || []).reduce((sum, it) => sum + ((it.subtotal || 0) || (it.quantity * (it.unit_price || 0))), 0);
  }

  getItemsTooltip(wo: WorkOrder): string {
    return (wo.items || [])
      .map(it => `• ${it.sku} — ${it.product_name} (${it.quantity} uds)`)
      .join('\n');
  }

  getStockStatus(p: ProductInventory): StockStatus {
    return resolveStockStatus(p);
  }

  getStockStatusLabel(p: ProductInventory): string {
    return getStockStatusLabel(this.getStockStatus(p));
  }

  getStockStatusChipClass(p: ProductInventory): string {
    return getStockStatusChipClass(this.getStockStatus(p));
  }

  getStockAlertProgress(p: ProductInventory): number {
    const denom = Math.max(1, (p.reorder_point || 10) * 3);
    return Math.min(100, Math.round((Math.max(0, p.available_qty) / denom) * 100));
  }

  getRoleLabel(role: string): string {
    const map: Record<string, string> = {
      admin: 'Administrador', supervisor: 'Supervisor', operario: 'Operario',
    };
    return map[role] ?? role;
  }

  getRoleBadgeClass(role: string): string {
    const map: Record<string, string> = {
      admin: 'role-admin', supervisor: 'role-supervisor', operario: 'role-operario',
    };
    return map[role] ?? '';
  }

  // ── Gestión de Layout (Mesas, Zonas, Estanterías y Reubicación) ────────────
  loadLayout(): void {
    this.layoutLoading.set(true);
    this.layoutService.getLayout().subscribe({
      next: data => {
        this.layoutTables.set(data.tables);
        this.layoutZones.set(data.zones);
        this.layoutMovements.set(data.movements);
        this.layoutLoading.set(false);
      },
      error: () => {
        this.layoutLoading.set(false);
        this.snackBar.open('No se pudo cargar el layout de bodega.', 'Cerrar', { duration: 4000 });
      },
    });
  }

  selectLayoutLocation(loc: LayoutLocation): void {
    this.movingItem.set(null);
    this.selectedLocationId.update(cur => cur === loc.id ? null : loc.id);
  }

  toggleTableQr(table: LayoutLocation, event: Event): void {
    event.stopPropagation();
    this.expandedTableQrId.update(cur => cur === table.id ? null : table.id);
  }

  getTableCodeMode(tableId: number): 'qr' | 'barcode' {
    return this.tableCodeModeMap()[tableId] ?? 'qr';
  }

  toggleTableCodeMode(tableId: number): void {
    const nextMode = this.getTableCodeMode(tableId) === 'qr' ? 'barcode' : 'qr';
    this.tableCodeModeMap.update(prev => ({ ...prev, [tableId]: nextMode }));
  }

  openNewTableForm(): void {
    this.showZoneForm.set(false);
    this.rackTargetZone.set(null);
    this.editingRack.set(null);
    this.editingTable.set(null);
    this.tableFormCode.set('');
    this.tableFormName.set('');
    this.showTableForm.set(true);
  }

  openEditTableForm(table: LayoutLocation, event: Event): void {
    event.stopPropagation();
    this.showZoneForm.set(false);
    this.rackTargetZone.set(null);
    this.editingRack.set(null);
    this.editingTable.set(table);
    this.tableFormCode.set(table.code);
    this.tableFormName.set(table.name);
    this.showTableForm.set(true);
  }

  saveTableForm(): void {
    const code = this.tableFormCode().trim().toUpperCase();
    const name = this.tableFormName().trim();
    if (!code) {
      this.snackBar.open('Ingresa el código de la mesa (ej: M-05).', 'Cerrar', { duration: 3000 });
      return;
    }
    this.savingLayout.set(true);
    const editing = this.editingTable();
    const obs$ = editing
      ? this.layoutService.updateTable(editing.id, { code, name: name || code })
      : this.layoutService.createTable({ code, name: name || `Mesa ${code}` });

    obs$.subscribe({
      next: () => {
        this.savingLayout.set(false);
        this.showTableForm.set(false);
        this.editingTable.set(null);
        this.snackBar.open(editing ? `✅ Mesa ${code} actualizada` : `✅ Mesa ${code} creada`, 'OK', { duration: 3000 });
        this.loadLayout();
        this.loadInventory();
      },
      error: err => {
        this.savingLayout.set(false);
        this.snackBar.open(`❌ ${err.error?.detail ?? 'Error al guardar la mesa'}`, 'Cerrar', { duration: 4500 });
      },
    });
  }

  deleteTable(table: LayoutLocation, event: Event): void {
    event.stopPropagation();
    if (table.is_occupied) {
      this.selectedLocationId.set(table.id);
      this.snackBar.open(
        `⚠️ La mesa ${table.code} tiene ${table.total_units} unidad(es). Reubícalas primero desde el detalle.`,
        'OK',
        { duration: 5000 }
      );
      return;
    }
    if (!confirm(`¿Eliminar la mesa ${table.code} (${table.name})?`)) return;
    this.layoutService.deleteTable(table.id).subscribe({
      next: () => {
        if (this.selectedLocationId() === table.id) this.selectedLocationId.set(null);
        this.snackBar.open(`Mesa ${table.code} eliminada`, 'OK', { duration: 3000 });
        this.loadLayout();
      },
      error: err => this.snackBar.open(`❌ ${err.error?.detail ?? 'No se pudo eliminar la mesa'}`, 'Cerrar', { duration: 4500 }),
    });
  }

  openNewZoneForm(): void {
    this.showTableForm.set(false);
    this.rackTargetZone.set(null);
    this.editingRack.set(null);
    this.editingZone.set(null);
    this.zoneFormCode.set('');
    this.zoneFormName.set('');
    this.zoneFormColor.set('#6366f1');
    this.zoneFormRacks.set('');
    this.showZoneForm.set(true);
  }

  openEditZoneForm(zone: LayoutZone): void {
    this.showTableForm.set(false);
    this.rackTargetZone.set(null);
    this.editingRack.set(null);
    this.editingZone.set(zone);
    this.zoneFormCode.set(zone.code);
    this.zoneFormName.set(zone.name);
    this.zoneFormColor.set(zone.color);
    this.zoneFormRacks.set('');
    this.showZoneForm.set(true);
  }

  saveZoneForm(): void {
    const code = this.zoneFormCode().trim().toUpperCase();
    const name = this.zoneFormName().trim();
    const color = this.zoneFormColor().trim() || '#6366f1';
    if (!code || !name) {
      this.snackBar.open('Código y nombre de zona son requeridos.', 'Cerrar', { duration: 3000 });
      return;
    }
    this.savingLayout.set(true);
    const editing = this.editingZone();
    if (editing) {
      this.layoutService.updateZone(editing.id, { code, name, color }).subscribe({
        next: () => {
          this.savingLayout.set(false);
          this.showZoneForm.set(false);
          this.editingZone.set(null);
          this.snackBar.open(`✅ Zona ${code} actualizada`, 'OK', { duration: 3000 });
          this.loadLayout();
        },
        error: err => {
          this.savingLayout.set(false);
          this.snackBar.open(`❌ ${err.error?.detail ?? 'Error al actualizar zona'}`, 'Cerrar', { duration: 4500 });
        },
      });
    } else {
      const racks = this.zoneFormRacks()
        .split(',')
        .map(r => r.trim().toUpperCase())
        .filter(Boolean);
      this.layoutService.createZone({ code, name, color, racks }).subscribe({
        next: () => {
          this.savingLayout.set(false);
          this.showZoneForm.set(false);
          this.snackBar.open(`✅ Zona ${code} creada`, 'OK', { duration: 3000 });
          this.loadLayout();
        },
        error: err => {
          this.savingLayout.set(false);
          this.snackBar.open(`❌ ${err.error?.detail ?? 'Error al crear zona'}`, 'Cerrar', { duration: 4500 });
        },
      });
    }
  }

  deleteZone(zone: LayoutZone): void {
    if (zone.occupied_racks_count > 0) {
      this.snackBar.open(
        `⚠️ La zona ${zone.code} tiene ${zone.occupied_racks_count} estantería(s) ocupadas. Reubica los productos primero.`,
        'OK',
        { duration: 5000 }
      );
      return;
    }
    if (!confirm(`¿Eliminar la zona ${zone.code} (${zone.name}) y sus estanterías vacías?`)) return;
    this.layoutService.deleteZone(zone.id).subscribe({
      next: () => {
        if (this.selectedLocation()?.zone_id === zone.id) this.selectedLocationId.set(null);
        this.snackBar.open(`Zona ${zone.code} eliminada`, 'OK', { duration: 3000 });
        this.loadLayout();
      },
      error: err => this.snackBar.open(`❌ ${err.error?.detail ?? 'Error al eliminar zona'}`, 'Cerrar', { duration: 4500 }),
    });
  }

  openNewRackForm(zone: LayoutZone): void {
    this.showTableForm.set(false);
    this.showZoneForm.set(false);
    this.editingRack.set(null);
    this.rackTargetZone.set(zone);
    this.rackFormCode.set(`${zone.code}-`);
    this.rackFormName.set('');
  }

  openEditRackForm(rack: LayoutLocation, event: Event): void {
    event.stopPropagation();
    this.showTableForm.set(false);
    this.showZoneForm.set(false);
    this.rackTargetZone.set(null);
    this.editingRack.set(rack);
    this.rackFormCode.set(rack.code);
    this.rackFormName.set(rack.name);
  }

  cancelRackForm(): void {
    this.rackTargetZone.set(null);
    this.editingRack.set(null);
  }

  saveRackForm(): void {
    const code = this.rackFormCode().trim().toUpperCase();
    const name = this.rackFormName().trim();
    if (!code) {
      this.snackBar.open('Ingresa el código de la estantería (ej: E-01).', 'Cerrar', { duration: 3000 });
      return;
    }
    this.savingLayout.set(true);
    const editing = this.editingRack();
    const targetZone = this.rackTargetZone();

    const obs$ = editing
      ? this.layoutService.updateRack(editing.id, { code, name: name || `Estantería ${code}` })
      : this.layoutService.createRack(targetZone!.id, { code, name: name || `Estantería ${code}` });

    obs$.subscribe({
      next: () => {
        this.savingLayout.set(false);
        this.cancelRackForm();
        this.snackBar.open(editing ? `✅ Estantería ${code} actualizada` : `✅ Estantería ${code} agregada`, 'OK', { duration: 3000 });
        this.loadLayout();
        this.loadInventory();
      },
      error: err => {
        this.savingLayout.set(false);
        this.snackBar.open(`❌ ${err.error?.detail ?? 'Error al guardar estantería'}`, 'Cerrar', { duration: 4500 });
      },
    });
  }

  deleteRack(rack: LayoutLocation, event: Event): void {
    event.stopPropagation();
    if (rack.is_occupied) {
      this.selectedLocationId.set(rack.id);
      this.snackBar.open(
        `⚠️ La estantería ${rack.code} tiene ${rack.total_units} unidad(es). Reubícalas antes de eliminarla.`,
        'OK',
        { duration: 5000 }
      );
      return;
    }
    if (!confirm(`¿Eliminar la estantería vacía ${rack.code}?`)) return;
    this.layoutService.deleteRack(rack.id).subscribe({
      next: () => {
        if (this.selectedLocationId() === rack.id) this.selectedLocationId.set(null);
        this.snackBar.open(`Estantería ${rack.code} eliminada`, 'OK', { duration: 3000 });
        this.loadLayout();
      },
      error: err => this.snackBar.open(`❌ ${err.error?.detail ?? 'No se pudo eliminar la estantería'}`, 'Cerrar', { duration: 4500 }),
    });
  }

  openMoveItemForm(loc: LayoutLocation, item: LocationItemDetail): void {
    this.movingItem.set(item);
    this.moveQty.set(item.quantity);
    const other = this.allLayoutLocations().find(l => l.id !== loc.id);
    this.moveDestCode.set(other ? other.code : '');
  }

  submitMoveItem(): void {
    const sourceLoc = this.selectedLocation();
    const item = this.movingItem();
    if (!sourceLoc || !item) return;

    const dest = this.moveDestCode().trim().toUpperCase();
    const qty = Number(this.moveQty());
    if (!dest) {
      this.snackBar.open('Selecciona una ubicación de destino.', 'Cerrar', { duration: 3000 });
      return;
    }
    if (isNaN(qty) || qty < 1 || qty > item.quantity) {
      this.snackBar.open(`Cantidad inválida (1 a ${item.quantity}).`, 'Cerrar', { duration: 3000 });
      return;
    }

    this.savingMove.set(true);
    this.inventoryService.registerPutaway({
      sku: item.sku,
      quantity: qty,
      location: dest,
      source_location: sourceLoc.code,
      notes: `Reubicación desde Supervisor (${sourceLoc.code} → ${dest})`,
    }).subscribe({
      next: () => {
        this.savingMove.set(false);
        this.movingItem.set(null);
        this.snackBar.open(`✅ Movido ${item.sku} x${qty}: ${sourceLoc.code} → ${dest}`, 'OK', { duration: 3500 });
        this.loadLayout();
        this.loadInventory();
      },
      error: err => {
        this.savingMove.set(false);
        this.snackBar.open(`❌ ${err.error?.detail ?? 'Error al mover producto'}`, 'Cerrar', { duration: 4500 });
      },
    });
  }

  private isMotionFlagTrue(val: unknown): boolean {
    return val === true || val === 1 || val === 'true' || val === '1';
  }

  private parseIotTimestampMs(raw: string | null | undefined): number {
    if (!raw) return NaN;
    const hasTz = /[zZ]$|[+-]\d{2}:\d{2}$/.test(raw);
    return Date.parse(hasTz ? raw : `${raw}Z`);
  }

  getIotOfflineReason(): string {
    if (!this.iotConnected()) {
      return 'No hay conexión con el servicio de Telemetría IoT.';
    }
    if (this.iotReadings().length === 0) {
      return 'No se detectan sensores activos ni lecturas registradas en el servicio IoT.';
    }
    const age = this.iotSecondsSinceLastReading();
    const loc = this.iotData().locationName || this.iotData().locationCode || 'bodega';
    const mac = this.iotData().macAddress ? ` (MAC: ${this.iotData().macAddress})` : '';
    return `El sensor en ${loc}${mac} dejó de enviar datos hace ${this.formatDuration(age ?? 0)} (umbral: ${this.IOT_STALE_SECONDS}s). Verifica energía, WiFi o cableado.`;
  }

  private notifyIoTOfflineIfNeeded(reason: string): void {
    if (this.offlineAlertSent) return;
    this.offlineAlertSent = true;
    this.snackBar.open(
      `⚠️ ALERTA IoT: ${reason}`,
      'Ver IoT',
      { duration: 7000, panelClass: ['error-snack'] }
    ).onAction().subscribe(() => this.activeTab.set(5));
  }

  getBiTempAlertProgress(temp: number): number {
    return Math.min(100, Math.max(15, Math.round((temp / 50) * 100)));
  }

  clearBiTempAlerts(): void {
    const activeId = this.iotTempAlert() ? this.biLatestReadingId() : null;
    for (const alert of this.biTempAlerts()) {
      if (alert.id !== activeId) {
        this.dismissedBiTempAlertIds.add(alert.id);
      }
    }
    this.biTempAlerts.update(list =>
      activeId !== null ? list.filter(a => a.id === activeId) : []
    );
  }

  private syncBiTempAlerts(readings: IotTelemetryReading[]): void {
    const map = new Map<number, BiTempAlert>();
    for (const existing of this.biTempAlerts()) {
      if (!this.dismissedBiTempAlertIds.has(existing.id)) {
        map.set(existing.id, existing);
      }
    }
    for (const r of readings) {
      if (r.temperature === null || r.temperature === undefined) continue;
      const t = +Number(r.temperature).toFixed(1);
      if (t < this.IOT_TEMP_ALERT_THRESHOLD) continue;
      if (this.dismissedBiTempAlertIds.has(r.id)) continue;
      const tsMs = this.parseIotTimestampMs(r.created_at);
      map.set(r.id, {
        id: r.id,
        temperature: t,
        humidity: r.humidity !== null && r.humidity !== undefined ? Math.round(Number(r.humidity)) : null,
        locationCode: r.location_code || '',
        locationName: r.location_name || '',
        macAddress: r.mac_address || '',
        timestamp: !isNaN(tsMs) ? new Date(tsMs) : new Date(),
      });
    }
    const merged = Array.from(map.values())
      .sort((a, b) => (b.timestamp.getTime() - a.timestamp.getTime()) || (b.id - a.id))
      .slice(0, 30);

    const prev = this.biTempAlerts();
    const changed =
      merged.length !== prev.length ||
      merged.some((item, idx) => item.id !== prev[idx]?.id || item.temperature !== prev[idx]?.temperature);
    if (changed) {
      this.biTempAlerts.set(merged);
    }
  }

  private applyIoTReadings(readings: IotTelemetryReading[]): void {
    this.iotInitialized.set(true);
    this.setSignalIfChanged(this.iotReadings, readings);
    this.iotConnected.set(true);
    this.iotError.set('');
    this.syncBiTempAlerts(readings);

    const latest = readings[0];
    if (!latest) {
      this.iotSecondsSinceLastReading.set(null);
      this.iotData.set({
        temperature: null,
        humidity: null,
        impactAlert: false,
        lastUpdate: null,
        macAddress: '',
        locationCode: '',
        locationName: '',
      });
      this.notifyIoTOfflineIfNeeded('No se detectan sensores activos ni lecturas recibidas.');
      return;
    }

    const temp = latest.temperature !== null && latest.temperature !== undefined
      ? +Number(latest.temperature).toFixed(1)
      : null;
    const hum = latest.humidity !== null && latest.humidity !== undefined
      ? Math.round(Number(latest.humidity))
      : null;

    const nowMs = Date.now();
    const latestMs = this.parseIotTimestampMs(latest.created_at);
    const ageSec = !isNaN(latestMs) ? Math.max(0, Math.floor((nowMs - latestMs) / 1000)) : 0;
    this.iotSecondsSinceLastReading.set(ageSec);
    const isStale = ageSec > this.IOT_STALE_SECONDS;

    // Mantener visible una detección de movimiento si ocurrió en la lectura actual o hace ≤ 15 segundos
    const recentMotionReading = !isStale
      ? readings.find(r => {
        if (!this.isMotionFlagTrue(r.motion_detected)) return false;
        const ts = this.parseIotTimestampMs(r.created_at);
        return r.id === latest.id || (!isNaN(ts) && nowMs - ts <= 15000);
      })
      : undefined;
    const motionAlert = !!recentMotionReading;
    const locLabel = latest.location_name || latest.location_code || 'bodega';

    this.iotData.set({
      temperature: temp,
      humidity: hum,
      impactAlert: motionAlert,
      lastUpdate: !isNaN(latestMs) ? new Date(latestMs) : new Date(),
      macAddress: latest.mac_address || '',
      locationCode: latest.location_code || '',
      locationName: latest.location_name || '',
    });

    // 1. Alerta si el sensor dejó de enviar datos (> 30s sin lecturas nuevas)
    if (isStale) {
      this.notifyIoTOfflineIfNeeded(`Sensor sin datos en ${locLabel} hace ${this.formatDuration(ageSec)}.`);
      return;
    }
    this.offlineAlertSent = false;

    // 2. Alerta si el ESP32 responde pero algún sensor físico (temperatura/humedad) devuelve null
    if ((temp === null || hum === null) && this.lastAlertedMissingReadingId !== latest.id) {
      this.lastAlertedMissingReadingId = latest.id;
      const missingParts = [temp === null ? 'temperatura' : '', hum === null ? 'humedad' : '']
        .filter(Boolean)
        .join(' y ');
      this.snackBar.open(
        `⚠️ ALERTA IoT: Sensor de ${missingParts} no detectado en ${locLabel}`,
        'Ver IoT',
        { duration: 6500, panelClass: ['error-snack'] }
      ).onAction().subscribe(() => this.activeTab.set(5));
    }

    // 3. Alerta si temperatura >= 30°C
    if (temp !== null && temp >= this.IOT_TEMP_ALERT_THRESHOLD && this.lastAlertedTempReadingId !== latest.id) {
      this.lastAlertedTempReadingId = latest.id;
      this.snackBar.open(
        `🔥 ALERTA IoT: Temperatura alta (${temp}°C ≥ ${this.IOT_TEMP_ALERT_THRESHOLD}°C) en ${locLabel}`,
        'Ver IoT',
        { duration: 6000, panelClass: ['error-snack'] }
      ).onAction().subscribe(() => this.activeTab.set(5));
    }

    // 4. Alerta si se detecta movimiento
    if (recentMotionReading && this.lastAlertedMotionReadingId !== recentMotionReading.id) {
      this.lastAlertedMotionReadingId = recentMotionReading.id;
      const mLoc = recentMotionReading.location_name || recentMotionReading.location_code || locLabel;
      this.snackBar.open(
        `🚨 ALERTA IoT: Movimiento detectado en ${mLoc}`,
        'Ver IoT',
        { duration: 6000, panelClass: ['error-snack'] }
      ).onAction().subscribe(() => this.activeTab.set(5));
    }
  }

  loadIoTTelemetry(): void {
    this.iotLoading.set(true);
    this.iotService.getLatest(50).subscribe({
      next: readings => {
        this.applyIoTReadings(readings);
        this.iotLoading.set(false);
      },
      error: () => {
        this.iotInitialized.set(true);
        this.iotConnected.set(false);
        this.iotError.set('No se pudo conectar con el servicio de Telemetría IoT.');
        this.iotLoading.set(false);
        this.notifyIoTOfflineIfNeeded('Sin conexión con el servicio de Telemetría IoT.');
      },
    });
  }

  private startIoTPolling(): void {
    this.iotLoading.set(true);
    this.iotPollSub = interval(this.AUTO_REFRESH_MS).pipe(
      startWith(0),
      filter(() => this.isPageVisible()),
      exhaustMap(() =>
        this.iotService.getLatest(50).pipe(
          catchError(() => {
            this.iotInitialized.set(true);
            this.iotConnected.set(false);
            this.iotError.set('No se pudo conectar con el servicio de Telemetría IoT.');
            this.iotLoading.set(false);
            this.notifyIoTOfflineIfNeeded('Sin conexión con el servicio de Telemetría IoT.');
            return of(null);
          })
        )
      )
    ).subscribe({
      next: readings => {
        this.iotLoading.set(false);
        if (readings) {
          this.applyIoTReadings(readings);
        }
      },
    });
  }

  logout(): void { this.authService.logout(); }
}
