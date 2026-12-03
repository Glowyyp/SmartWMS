// ui/OrderViewModel.kt
// ViewModel compartido entre todos los fragments.
// Carga pedidos de bodega REALES desde la API del backend.
// Filtra por el email del operario logueado para mostrar solo sus pedidos asignados.

package com.smartwms.operario.ui

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.LiveData
import androidx.lifecycle.MutableLiveData
import androidx.lifecycle.viewModelScope
import com.smartwms.operario.data.api.ApiService
import com.smartwms.operario.data.api.MfaStatusResponse
import com.smartwms.operario.data.api.OperarioDto
import com.smartwms.operario.data.api.OrderDto
import com.smartwms.operario.data.api.OrderReopenRequest
import com.smartwms.operario.data.api.OrderStatusUpdateRequest
import com.smartwms.operario.data.api.PrepareWorkOrderRequest
import com.smartwms.operario.data.api.PrepareWorkOrderResponse
import com.smartwms.operario.data.api.Product
import com.smartwms.operario.data.api.PutawayRequest
import com.smartwms.operario.data.api.PutawayResponse
import com.smartwms.operario.data.api.RetrofitClient
import com.smartwms.operario.data.api.WarehouseLocationItem
import com.smartwms.operario.data.api.WorkOrder
import com.smartwms.operario.data.api.WorkOrderCreateRequest
import com.smartwms.operario.data.local.TokenStore
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

class OrderViewModel(application: Application) : AndroidViewModel(application) {

    private val tokenStore = TokenStore(application.applicationContext)
    private val api: ApiService = RetrofitClient.apiService

    // ── Estado: lista de pedidos pendientes asignados al operario ─────────────
    private val _workOrders = MutableLiveData<List<WorkOrder>>(emptyList())
    val workOrders: LiveData<List<WorkOrder>> = _workOrders

    // ── Estado: TODOS los pedidos (pendientes + despachados + cancelados) ──────
    // Usado por HistorialFragment y HomeFragment (historial de hoy)
    private val _allOrders = MutableLiveData<List<WorkOrder>>(emptyList())
    val allOrders: LiveData<List<WorkOrder>> = _allOrders

    // ── Estado: lista de órdenes (ORD-XXXX) y operarios ──────────────────────
    private val _orders = MutableLiveData<List<OrderDto>>(emptyList())
    val orders: LiveData<List<OrderDto>> = _orders

    private val _operarios = MutableLiveData<List<OperarioDto>>(emptyList())
    val operarios: LiveData<List<OperarioDto>> = _operarios

    // ── Estado: pedido actualmente seleccionado para despachar ────────────────
    private val _selectedOrder = MutableLiveData<WorkOrder?>(null)
    val selectedOrder: LiveData<WorkOrder?> = _selectedOrder

    // ── Estado: mapa de SKU → Product (con warehouse_location) ───────────────
    private val _inventoryMap = MutableLiveData<Map<String, Product>>(emptyMap())
    val inventoryMap: LiveData<Map<String, Product>> = _inventoryMap

    private val _warehouseLocations = MutableLiveData<List<WarehouseLocationItem>>(emptyList())
    val warehouseLocations: LiveData<List<WarehouseLocationItem>> = _warehouseLocations

    // ── Estado: loading y error ───────────────────────────────────────────────
    private val _isLoading = MutableLiveData(false)
    val isLoading: LiveData<Boolean> = _isLoading

    private val _error = MutableLiveData<String?>(null)
    val error: LiveData<String?> = _error

    private val _dispatchResult = MutableLiveData<WorkOrder?>(null)
    val dispatchResult: LiveData<WorkOrder?> = _dispatchResult

    // ── Info del usuario logueado (expuesta para HomeFragment) ────────────────
    var currentUserEmail: String = ""
        private set
    var currentUserRole: String = ""
        private set

    private val _userRole = MutableLiveData<String>("")
    val userRole: LiveData<String> = _userRole

    fun isSupervisorOrAdmin(): Boolean =
        currentUserRole.lowercase() in setOf("supervisor", "admin")

    // ── Estado: MFA del usuario logueado ──────────────────────────────────────
    private val _mfaStatus = MutableLiveData<MfaStatusResponse?>(null)
    val mfaStatus: LiveData<MfaStatusResponse?> = _mfaStatus

    // ── Estado: SKUs recolectados para el pedido activo ───────────────────────
    private val scanAccumulator = PickingScanAccumulator()
    private val persistMutex = Mutex()
    private val _pickedSkus = MutableLiveData<Map<String, Int>>(emptyMap())
    val pickedSkus: LiveData<Map<String, Int>> = _pickedSkus

    init {
        loadUserInfo()
        loadInventory()
        loadWarehouseLocations()
        loadPendingOrders()
        loadAllOrders()
        loadMfaStatus()
        startPolling()
    }

    fun loadMfaStatus() {
        viewModelScope.launch {
            try {
                val token = tokenStore.bearerToken()
                val resp = api.getMfaStatus(token)
                if (resp.isSuccessful) {
                    _mfaStatus.value = resp.body()
                }
            } catch (_: Exception) {
            }
        }
    }

    // ── INFO DEL USUARIO ──────────────────────────────────────────────────────
    private fun loadUserInfo() {
        viewModelScope.launch {
            currentUserEmail = tokenStore.getEmail() ?: ""
            currentUserRole  = tokenStore.getRole()  ?: "operario"
            _userRole.postValue(currentUserRole)
            // Solo supervisores y administradores consultan órdenes entrantes
            if (isSupervisorOrAdmin()) {
                loadOrders()
            }
        }
    }

    // ── CARGA DE INVENTARIO ───────────────────────────────────────────────────
    fun refreshInventory() {
        loadInventory()
        loadWarehouseLocations()
    }

    private fun loadWarehouseLocations() {
        viewModelScope.launch {
            try {
                val token = tokenStore.bearerToken()
                val resp = api.getWarehouseLocations(token)
                if (resp.isSuccessful) {
                    _warehouseLocations.postValue(resp.body() ?: emptyList())
                }
            } catch (_: Exception) {
            }
        }
    }

    /**
     * Carga el inventario completo para tener warehouse_location de cada SKU.
     * Esta es la misma fuente de datos que el Supervisor usa en Layout.
     */
    private fun loadInventory() {
        viewModelScope.launch {
            try {
                val token = tokenStore.bearerToken()
                val response = api.getInventory(token)
                if (response.isSuccessful) {
                    val map = response.body()?.associateBy { it.sku } ?: emptyMap()
                    _inventoryMap.postValue(map)
                }
            } catch (e: Exception) {
                // Inventario no crítico para el flujo — no bloqueamos al operario
            }
        }
    }

    /**
     * Devuelve la ubicación física de un SKU desde el inventario real.
     * Fuente única de verdad: mismo campo que usa el Layout del Supervisor.
     */
    fun getSkuLocation(sku: String): String? {
        return _inventoryMap.value?.get(sku)?.warehouseLocation
    }

    fun getSkuWeight(sku: String): Double? {
        return _inventoryMap.value?.get(sku)?.weight
    }

    fun getSkuVolume(sku: String): Double? {
        val prod = _inventoryMap.value?.get(sku) ?: return null
        return prod.estimatedVolume ?: if (prod.length != null && prod.width != null && prod.height != null) {
            prod.length * prod.width * prod.height
        } else null
    }

    // ── CARGA DE PEDIDOS PENDIENTES ───────────────────────────────────────────
    /**
     * Carga los pedidos PENDIENTES asignados a ESTE operario.
     * Usa assigned_to=email para que el backend filtre:
     *   - Pedidos con assigned_operario_email == email del operario actual
     *   - Pedidos con assigned_operario_email == NULL (sin asignar, visible para todos)
     */
    companion object {
        const val ACTIVE_WO_STATUSES = "pending,assigned,in_preparation,in_progress"
    }

    fun loadOrders(status: String? = null, query: String? = null) {
        viewModelScope.launch {
            try {
                val role = (tokenStore.getRole() ?: "operario").lowercase()
                if (role !in setOf("supervisor", "admin")) return@launch
                val token = tokenStore.bearerToken()
                if (token == "Bearer ") return@launch
                val resp = api.getOrders(token, status = status, limit = 100, query = query)
                if (resp.isSuccessful) {
                    _orders.postValue(resp.body() ?: emptyList())
                }
            } catch (_: Exception) {
            }
        }
    }

    fun loadOperarios() {
        viewModelScope.launch {
            try {
                val role = (tokenStore.getRole() ?: "operario").lowercase()
                if (role !in setOf("supervisor", "admin")) return@launch
                val token = tokenStore.bearerToken()
                if (token == "Bearer ") return@launch
                val resp = api.getOperarios(token)
                if (resp.isSuccessful) {
                    _operarios.postValue(resp.body() ?: emptyList())
                }
            } catch (_: Exception) {
            }
        }
    }

    fun loadPendingOrders() {
        viewModelScope.launch {
            _isLoading.postValue(true)
            _error.postValue(null)
            try {
                val token = tokenStore.bearerToken()
                val email = tokenStore.getEmail()
                val response = api.getWorkOrders(
                    token = token,
                    status = ACTIVE_WO_STATUSES,
                    assignedTo = email
                )
                if (response.isSuccessful) {
                    val orders = response.body() ?: emptyList()
                    _workOrders.postValue(orders)
                    // Restaurar pedido activo si existe y está en la lista de activos
                    val activeId = tokenStore.getActiveOrderId()
                    if (activeId != null && _selectedOrder.value == null) {
                        val activeOrder = orders.find { it.id == activeId }
                        if (activeOrder != null) {
                            _selectedOrder.postValue(activeOrder)
                            val restored = scanAccumulator.reset(tokenStore.getPickedSkus(activeId))
                            _pickedSkus.postValue(restored)
                        } else {
                            tokenStore.saveActiveOrderId(null)
                        }
                    }
                } else {
                    _error.postValue("Error ${response.code()}: No se pudieron cargar los pedidos.")
                }
            } catch (e: Exception) {
                _error.postValue("Sin conexión al servidor. Verifica la red.")
            } finally {
                _isLoading.postValue(false)
            }
        }
    }

    // ── CARGA DE HISTORIAL COMPLETO ───────────────────────────────────────────
    /**
     * Carga TODOS los pedidos del operario (todos los estados).
     * Usado por HistorialFragment y HomeFragment (historial de hoy).
     */
    fun loadAllOrders() {
        viewModelScope.launch {
            try {
                val token = tokenStore.bearerToken()
                val email = tokenStore.getEmail()
                val response = api.getWorkOrders(
                    token = token,
                    status = null,
                    assignedTo = email
                )
                if (response.isSuccessful) {
                    _allOrders.postValue(response.body() ?: emptyList())
                }
            } catch (e: Exception) {
                // Silencioso — no bloquear la UI principal
            }
        }
    }

    // ── POLLING AUTOMÁTICO ────────────────────────────────────────────────────
    /**
     * Recarga pedidos cada 15 segundos para mantener sincronía con el Supervisor.
     * Si el Supervisor crea un pedido, aparece automáticamente en el Android.
     */
    private var pollingJob: Job? = null

    private fun startPolling() {
        pollingJob?.cancel()
        pollingJob = viewModelScope.launch {
            while (isActive) {
                delay(15_000L)
                try {
                    val token = tokenStore.bearerToken()
                    if (token == "Bearer ") continue
                    val email = tokenStore.getEmail()
                    val response = api.getWorkOrders(
                        token = token,
                        status = ACTIVE_WO_STATUSES,
                        assignedTo = email
                    )
                    if (response.isSuccessful) {
                        _workOrders.postValue(response.body() ?: emptyList())
                        loadInventory()
                        loadWarehouseLocations()
                        loadAllOrders()
                        loadOrders()
                    }
                } catch (_: Exception) { /* Silencioso */ }
            }
        }
    }

    fun resumePolling() {
        sendHeartbeat()
        if (pollingJob?.isActive != true) {
            startPolling()
        }
    }

    fun pausePolling() {
        stopPolling()
    }

    fun sendHeartbeat() {
        viewModelScope.launch {
            try {
                val token = tokenStore.bearerToken()
                if (token != "Bearer ") {
                    api.heartbeat(token)
                }
            } catch (_: Exception) { /* Silencioso */ }
        }
    }

    fun stopPolling() {
        pollingJob?.cancel()
        pollingJob = null
    }

    // ── SELECCIÓN Y DESPACHO ──────────────────────────────────────────────────

    fun selectOrder(order: WorkOrder) {
        _selectedOrder.value = order
        viewModelScope.launch {
            val existingStart = tokenStore.getActiveOrderStartTime()
            tokenStore.saveActiveOrderId(order.id, existingStart ?: System.currentTimeMillis())
            val restored = scanAccumulator.reset(tokenStore.getPickedSkus(order.id))
            _pickedSkus.postValue(restored)

            // Al iniciar preparación en móvil, sincronizar estado con backend -> Orden pasa a "En proceso"
            if (order.status.lowercase() in setOf("pending", "assigned")) {
                try {
                    val token = tokenStore.bearerToken()
                    if (token != "Bearer ") {
                        val resp = api.startWorkOrderPreparation(token, order.id)
                        if (resp.isSuccessful && resp.body() != null) {
                            val updated = resp.body()!!
                            if (_selectedOrder.value?.id == updated.id) {
                                _selectedOrder.postValue(updated)
                            }
                            _workOrders.postValue(
                                (_workOrders.value ?: emptyList()).map { if (it.id == updated.id) updated else it }
                            )
                            _allOrders.postValue(
                                (_allOrders.value ?: emptyList()).map { if (it.id == updated.id) updated else it }
                            )
                            loadOrders()
                        }
                    }
                } catch (_: Exception) {
                    // Continuar picking local aunque falle el sync optimista
                }
            }
        }
    }

    fun clearSelectedOrder() {
        _selectedOrder.value = null
        val cleared = scanAccumulator.reset(emptyMap())
        _pickedSkus.value = cleared
        viewModelScope.launch {
            tokenStore.saveActiveOrderId(null)
        }
    }

    /**
     * Registra el escaneo QR/barras o ingreso manual de un SKU marcando automáticamente
     * la cantidad total requerida de ese producto (ej. 500/500 en una sola lectura).
     * Serializa la persistencia en DataStore mediante Mutex para evitar carreras.
     */
    fun registerProductScan(rawCode: String): PickingScanAccumulator.ScanResult {
        val order = _selectedOrder.value ?: return PickingScanAccumulator.ScanResult.EmptyCode
        val specs = order.items.map {
            PickingScanAccumulator.OrderItemSpec(
                sku = it.sku,
                productName = it.productName,
                requiredQuantity = it.quantity
            )
        }
        val result = scanAccumulator.recordScan(rawCode, specs)
        if (result is PickingScanAccumulator.ScanResult.Added) {
            val snapshot = scanAccumulator.snapshot()
            _pickedSkus.value = snapshot
            persistPickedSnapshot(order.id)
        }
        return result
    }

    fun addSkuPicked(sku: String, maxQuantity: Int, quantityToAdd: Int = 1): Boolean {
        val order = _selectedOrder.value ?: return false
        val updated = scanAccumulator.addQuantity(sku, maxQuantity, quantityToAdd) ?: return false
        _pickedSkus.value = updated
        persistPickedSnapshot(order.id)
        return true
    }

    private fun persistPickedSnapshot(orderId: Int) {
        viewModelScope.launch {
            persistMutex.withLock {
                // Siempre persistir el estado más reciente para evitar sobrescrituras desordenadas
                val latest = scanAccumulator.snapshot()
                tokenStore.savePickedSkus(orderId, latest)
            }
        }
    }

    fun isPickingComplete(): Boolean {
        val order = _selectedOrder.value ?: return false
        val specs = order.items.map {
            PickingScanAccumulator.OrderItemSpec(
                sku = it.sku,
                productName = it.productName,
                requiredQuantity = it.quantity
            )
        }
        return scanAccumulator.isOrderComplete(specs)
    }

    /**
     * Despacha el pedido activo.
     * La transacción en el backend descuenta el stock físico atómicamente.
     * Al despacharse, el pedido desaparece de la lista de pendientes.
     */
    fun dispatchSelectedOrder(payload: com.smartwms.operario.data.api.DispatchIn? = null) {
        val order = _selectedOrder.value ?: return
        viewModelScope.launch {
            _isLoading.postValue(true)
            try {
                val token = tokenStore.bearerToken()
                val response = api.dispatchWorkOrder(token, order.id, payload)
                if (response.isSuccessful) {
                    val dispatched = response.body()!!
                    _dispatchResult.postValue(dispatched)
                    _workOrders.postValue(
                        _workOrders.value?.filter { it.id != dispatched.id } ?: emptyList()
                    )
                    // Reflejar inmediatamente el pedido despachado en allOrders (para "Pedidos de hoy" e Historial)
                    val currentAll = _allOrders.value?.toMutableList() ?: mutableListOf()
                    val existingIdx = currentAll.indexOfFirst { it.id == dispatched.id }
                    if (existingIdx >= 0) {
                        currentAll[existingIdx] = dispatched
                    } else {
                        currentAll.add(0, dispatched)
                    }
                    _allOrders.postValue(currentAll)
                    _selectedOrder.postValue(null)
                    _pickedSkus.postValue(scanAccumulator.reset(emptyMap()))
                    tokenStore.saveActiveOrderId(null)
                    // Actualizar pedidos pendientes, historial y órdenes tras despacho
                    loadPendingOrders()
                    loadAllOrders()
                    loadOrders()
                } else {
                    val errorBody = response.errorBody()?.string()
                    _error.postValue("Error al despachar: $errorBody")
                }
            } catch (e: Exception) {
                _error.postValue("Error de conexión: ${e.message}")
            } finally {
                _isLoading.postValue(false)
            }
        }
    }

    fun registerPutaway(
        sku: String,
        quantity: Int,
        location: String,
        sourceLocation: String? = null,
        notes: String? = null,
        onSuccess: (PutawayResponse) -> Unit,
        onError: (String) -> Unit
    ) {
        viewModelScope.launch {
            _isLoading.postValue(true)
            try {
                val token = tokenStore.bearerToken()
                val resp = api.registerPutaway(
                    token = token,
                    request = PutawayRequest(
                        sku = sku,
                        quantity = quantity,
                        location = location,
                        sourceLocation = sourceLocation,
                        notes = notes
                    )
                )
                if (resp.isSuccessful && resp.body() != null) {
                    val result = resp.body()!!
                    loadInventory()
                    loadWarehouseLocations()
                    onSuccess(result)
                } else {
                    val raw = resp.errorBody()?.string().orEmpty()
                    val detail = try {
                        org.json.JSONObject(raw).optString("detail").ifBlank { raw }
                    } catch (_: Exception) {
                        raw
                    }
                    onError(detail.ifBlank { "Error HTTP ${resp.code()} al registrar Putaway." })
                }
            } catch (e: Exception) {
                onError("Sin conexión al servidor: ${e.message}")
            } finally {
                _isLoading.postValue(false)
            }
        }
    }

    // ── OPERACIONES DE ÓRDENES Y CREACIÓN DE PEDIDOS VINCULADOS ───────────────

    private fun extractErrorDetail(raw: String?, fallback: String): String {
        val text = raw.orEmpty()
        return try {
            org.json.JSONObject(text).optString("detail").ifBlank { text.ifBlank { fallback } }
        } catch (_: Exception) {
            text.ifBlank { fallback }
        }
    }

    fun prepareWorkOrderFromOrder(
        orderRef: String,
        existingQuantities: Map<String, Int> = emptyMap(),
        onSuccess: (PrepareWorkOrderResponse) -> Unit,
        onError: (String) -> Unit
    ) {
        viewModelScope.launch {
            _isLoading.postValue(true)
            try {
                val token = tokenStore.bearerToken()
                val resp = api.prepareWorkOrder(
                    token = token,
                    request = PrepareWorkOrderRequest(
                        orderRef = orderRef.trim(),
                        existingQuantities = existingQuantities
                    )
                )
                if (resp.isSuccessful && resp.body() != null) {
                    onSuccess(resp.body()!!)
                } else {
                    onError(extractErrorDetail(resp.errorBody()?.string(), "Error HTTP ${resp.code()} al validar la orden."))
                }
            } catch (e: Exception) {
                onError("Sin conexión al servidor: ${e.message}")
            } finally {
                _isLoading.postValue(false)
            }
        }
    }

    fun createWorkOrderLinked(
        request: WorkOrderCreateRequest,
        onSuccess: (WorkOrder) -> Unit,
        onError: (String) -> Unit
    ) {
        viewModelScope.launch {
            _isLoading.postValue(true)
            try {
                val token = tokenStore.bearerToken()
                val resp = api.createWorkOrder(token, request)
                if (resp.isSuccessful && resp.body() != null) {
                    val created = resp.body()!!
                    loadPendingOrders()
                    loadAllOrders()
                    loadOrders()
                    loadInventory()
                    onSuccess(created)
                } else {
                    onError(extractErrorDetail(resp.errorBody()?.string(), "Error HTTP ${resp.code()} al crear el pedido."))
                }
            } catch (e: Exception) {
                onError("Sin conexión al servidor: ${e.message}")
            } finally {
                _isLoading.postValue(false)
            }
        }
    }

    fun updateOrderStatus(
        orderId: Int,
        newStatus: String,
        reason: String? = null,
        onSuccess: (OrderDto) -> Unit,
        onError: (String) -> Unit
    ) {
        viewModelScope.launch {
            _isLoading.postValue(true)
            try {
                val token = tokenStore.bearerToken()
                val resp = api.updateOrderStatus(
                    token = token,
                    orderId = orderId,
                    request = OrderStatusUpdateRequest(status = newStatus, reason = reason?.trim()?.ifBlank { null })
                )
                if (resp.isSuccessful && resp.body() != null) {
                    val updated = resp.body()!!
                    _orders.postValue((_orders.value ?: emptyList()).map { if (it.id == updated.id) updated else it })
                    onSuccess(updated)
                } else {
                    onError(extractErrorDetail(resp.errorBody()?.string(), "Error HTTP ${resp.code()} al actualizar estado."))
                }
            } catch (e: Exception) {
                onError("Sin conexión al servidor: ${e.message}")
            } finally {
                _isLoading.postValue(false)
            }
        }
    }

    fun reopenOrder(
        orderId: Int,
        reason: String,
        onSuccess: (OrderDto) -> Unit,
        onError: (String) -> Unit
    ) {
        viewModelScope.launch {
            _isLoading.postValue(true)
            try {
                val token = tokenStore.bearerToken()
                val resp = api.reopenOrder(token, orderId, OrderReopenRequest(reason = reason.trim()))
                if (resp.isSuccessful && resp.body() != null) {
                    val updated = resp.body()!!
                    _orders.postValue((_orders.value ?: emptyList()).map { if (it.id == updated.id) updated else it })
                    onSuccess(updated)
                } else {
                    onError(extractErrorDetail(resp.errorBody()?.string(), "Error HTTP ${resp.code()} al reabrir orden."))
                }
            } catch (e: Exception) {
                onError("Sin conexión al servidor: ${e.message}")
            } finally {
                _isLoading.postValue(false)
            }
        }
    }

    fun clearError() { _error.value = null }
    fun clearDispatchResult() { _dispatchResult.value = null }

    // ── COMPATIBILIDAD CON PickingFragment EXISTENTE ──────────────────────────
    // Mantiene la interfaz que PickingFragment ya usa con items/orderId
    // pero ahora conectado a la API real.

    val orderId: String get() = _selectedOrder.value?.orderNumber ?: "—"
}
