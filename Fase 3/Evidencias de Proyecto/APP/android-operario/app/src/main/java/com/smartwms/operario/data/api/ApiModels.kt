// data/api/ApiModels.kt
// Modelos de datos (Kotlin data classes que mapean la API REST de SmartWMS)

package com.smartwms.operario.data.api

import com.google.gson.annotations.SerializedName

// ─── Autenticacion ────────────────────────────────────────────────────────────

data class LoginRequest(
    val username: String,   // FastAPI OAuth2PasswordRequestForm usa "username"
    val password: String
)

data class LoginResponse(
    @SerializedName("access_token") val accessToken: String? = null,
    @SerializedName("token_type")   val tokenType: String? = null,
    val role: String,
    @SerializedName("mfa_required") val mfaRequired: Boolean = false,
    @SerializedName("mfa_token")    val mfaToken: String? = null,
    val stage: String? = null       // "verify" | "setup"
)

// Modelos para Autenticación Multifactor (MFA / TOTP)
data class MfaVerifyRequest(
    val code: String,
    @SerializedName("mfa_token") val mfaToken: String
)

data class MfaActivateRequest(
    val code: String,
    @SerializedName("mfa_token") val mfaToken: String? = null
)

data class MfaRecoverRequest(
    @SerializedName("recovery_code") val recoveryCode: String,
    @SerializedName("mfa_token")     val mfaToken: String
)

data class MfaSetupResponse(
    val secret: String,
    @SerializedName("provisioning_uri") val provisioningUri: String,
    @SerializedName("qr_code_svg")      val qrCodeSvg: String,
    @SerializedName("recovery_codes")   val recoveryCodes: List<String>,
    val issuer: String,
    @SerializedName("account_name")     val accountName: String
)

data class MfaStatusResponse(
    @SerializedName("mfa_enabled") val mfaEnabled: Boolean,
    @SerializedName("remaining_recovery_codes") val remainingRecoveryCodes: Int,
    @SerializedName("enabled_at") val enabledAt: String? = null
)


// ─── Inventario ───────────────────────────────────────────────────────────────

data class ProductLocationItem(
    @SerializedName("location_id")   val locationId: Int,
    @SerializedName("location_code") val locationCode: String,
    @SerializedName("location_name") val locationName: String,
    @SerializedName("location_type") val locationType: String,
    @SerializedName("zone_code")     val zoneCode: String? = null,
    val quantity: Int,
    @SerializedName("stored_at")     val storedAt: String? = null
)

data class Product(
    val id: Int,
    val sku: String,
    @SerializedName("product_name")       val productName: String,
    @SerializedName("stock_quantity")     val stockQuantity: Int,
    @SerializedName("unit_price")         val unitPrice: Double,
    @SerializedName("reorder_point")      val reorderPoint: Int,
    @SerializedName("is_low_stock")       val isLowStock: Boolean,
    @SerializedName("warehouse_location") val warehouseLocation: String?,  // Zona física (A, B, C, D)
    @SerializedName("reserved_qty")       val reservedQty: Int = 0,
    @SerializedName("available_qty")      val availableQty: Int = 0,
    @SerializedName("unlocated_qty")      val unlocatedQty: Int = 0,
    @SerializedName("location_stocks")    val locationStocks: List<ProductLocationItem> = emptyList(),
    val length: Double? = null,
    val width: Double? = null,
    val height: Double? = null,
    @SerializedName("dimensions_unit")    val dimensionsUnit: String = "cm",
    val weight: Double? = null,
    @SerializedName("weight_unit")        val weightUnit: String = "kg",
    @SerializedName("estimated_volume")   val estimatedVolume: Double? = null,
    @SerializedName("has_box")            val hasBox: Boolean = true
)

// ─── Chat ─────────────────────────────────────────────────────────────────────

data class ChatRequest(
    @SerializedName("text") val text: String,
    @SerializedName("message") val message: String = text
) {
    constructor(input: String) : this(text = input, message = input)
}

data class ChatButton(
    val label: String,
    val cmd: String
)

data class ChatReply(
    val text: String = "",
    val buttons: List<ChatButton>? = null
)

data class ChatResponse(
    val reply: ChatReply? = null,
    val response: String? = null
) {
    fun getDisplayText(): String {
        return reply?.text?.takeIf { it.isNotBlank() }
            ?: response?.takeIf { it.isNotBlank() }
            ?: "(sin respuesta)"
    }
}

// ─── Work Orders (Pedidos de Bodega) ─────────────────────────────────────────

data class WorkOrderItem(
    val id: Int,
    val sku: String,
    @SerializedName("product_name") val productName: String,
    val quantity: Int
)

data class WorkOrder(
    val id: Int,
    @SerializedName("order_number")            val orderNumber: String,
    val status: String,                         // "pending" | "in_preparation" | "dispatched" | "cancelled"
    @SerializedName("created_by_email")         val createdByEmail: String?,
    @SerializedName("assigned_operario_email")  val assignedOperarioEmail: String?,
    @SerializedName("dispatched_by_email")      val dispatchedByEmail: String?,
    @SerializedName("created_at")               val createdAt: String,
    @SerializedName("dispatched_at")            val dispatchedAt: String?,
    @SerializedName("cancelled_at")             val cancelledAt: String?,
    @SerializedName("total_weight")             val totalWeight: Double?,
    @SerializedName("total_volume")             val totalVolume: Double?,
    @SerializedName("packages_count")           val packagesCount: Int?,
    val items: List<WorkOrderItem>,
    @SerializedName("source_order_id")          val sourceOrderId: Int? = null,
    @SerializedName("source_order_code")        val sourceOrderCode: String? = null,
    @SerializedName("source_order_status")      val sourceOrderStatus: String? = null,
    @SerializedName("source_order_customer")    val sourceOrderCustomer: String? = null,
    @SerializedName("cancellation_reason")      val cancellationReason: String? = null
) {
    fun isActiveForPicking(): Boolean =
        status.lowercase() in setOf("pending", "assigned", "in_preparation", "in_progress")
}

// ─── Órdenes (ORD-XXXX) y Vinculación Obligatoria ─────────────────────────────

data class OrderItemDto(
    val id: Int = 0,
    val sku: String,
    @SerializedName("product_name") val productName: String? = null,
    val quantity: Int,
    @SerializedName("unit_price")   val unitPrice: Double = 0.0,
    val subtotal: Double = 0.0
)

data class OrderWorkOrderBriefDto(
    val id: Int,
    @SerializedName("order_number")            val orderNumber: String,
    val status: String,
    @SerializedName("assigned_operario_email") val assignedOperarioEmail: String? = null,
    @SerializedName("dispatched_by_email")     val dispatchedByEmail: String? = null,
    @SerializedName("created_at")              val createdAt: String? = null,
    @SerializedName("dispatched_at")           val dispatchedAt: String? = null,
    @SerializedName("cancelled_at")            val cancelledAt: String? = null,
    @SerializedName("cancellation_reason")     val cancellationReason: String? = null,
    @SerializedName("items_count")             val itemsCount: Int = 0,
    @SerializedName("total_units")             val totalUnits: Int = 0
)

data class OrderStatusHistoryDto(
    val id: Int,
    @SerializedName("order_id")        val orderId: Int,
    @SerializedName("from_status")     val fromStatus: String? = null,
    @SerializedName("to_status")       val toStatus: String,
    val reason: String? = null,
    @SerializedName("changed_by_name") val changedByName: String? = null,
    @SerializedName("changed_by_role") val changedByRole: String? = null,
    @SerializedName("created_at")      val createdAt: String
)

data class OrderDto(
    val id: Int,
    @SerializedName("external_order_id")           val externalOrderId: String,
    @SerializedName("source_external_id")          val sourceExternalId: String? = null,
    @SerializedName("customer_id")                 val customerId: String = "",
    @SerializedName("customer_name")               val customerName: String = "",
    @SerializedName("customer_email")              val customerEmail: String = "",
    val total: Double = 0.0,
    val status: String = "pending",
    @SerializedName("status_label")                val statusLabel: String? = null,
    @SerializedName("status_reason")               val statusReason: String? = null,
    @SerializedName("status_updated_by_name")      val statusUpdatedByName: String? = null,
    @SerializedName("status_updated_at")           val statusUpdatedAt: String? = null,
    @SerializedName("payment_status")              val paymentStatus: String? = "paid",
    @SerializedName("received_at")                 val receivedAt: String = "",
    @SerializedName("completed_at")                val completedAt: String? = null,
    @SerializedName("cancelled_at")                val cancelledAt: String? = null,
    @SerializedName("work_orders_count")           val workOrdersCount: Int = 0,
    @SerializedName("work_orders_completed_count") val workOrdersCompletedCount: Int = 0,
    val items: List<OrderItemDto> = emptyList(),
    @SerializedName("work_orders")                 val workOrders: List<OrderWorkOrderBriefDto> = emptyList(),
    @SerializedName("status_history")              val statusHistory: List<OrderStatusHistoryDto> = emptyList()
)

data class OrderStatusUpdateRequest(
    val status: String,
    val reason: String? = null
)

data class OrderReopenRequest(
    val reason: String
)

data class PrepareWorkOrderRequest(
    @SerializedName("order_ref")           val orderRef: String,
    @SerializedName("existing_quantities") val existingQuantities: Map<String, Int> = emptyMap()
)

data class PreparedOrderItemDto(
    val sku: String,
    @SerializedName("product_name")  val productName: String,
    val quantity: Int,
    @SerializedName("available_qty") val availableQty: Int
)

data class InsufficientStockItemDto(
    val sku: String,
    @SerializedName("product_name") val productName: String,
    val requested: Int,
    val available: Int
)

data class PrepareWorkOrderResponse(
    val ok: Boolean,
    @SerializedName("order_id")           val orderId: Int,
    @SerializedName("external_order_id")  val externalOrderId: String,
    @SerializedName("customer_name")      val customerName: String,
    @SerializedName("order_status")       val orderStatus: String? = null,
    val items: List<PreparedOrderItemDto> = emptyList(),
    @SerializedName("insufficient_items") val insufficientItems: List<InsufficientStockItemDto> = emptyList(),
    @SerializedName("error_message")      val errorMessage: String? = null
)

data class WorkOrderItemInDto(
    val sku: String,
    val quantity: Int
)

data class WorkOrderCreateRequest(
    @SerializedName("source_order_id")         val sourceOrderId: Int,
    @SerializedName("source_order_code")       val sourceOrderCode: String? = null,
    val items: List<WorkOrderItemInDto>,
    @SerializedName("assigned_operario_id")    val assignedOperarioId: Int? = null,
    @SerializedName("assigned_operario_email") val assignedOperarioEmail: String? = null
)

data class OperarioDto(
    val id: Int,
    val email: String,
    @SerializedName("full_name") val fullName: String? = null
)

data class CancelWorkOrderRequest(
    val reason: String? = null
)

object OrderStatusUiHelper {
    const val MANDATORY_ORDER_LINK_MESSAGE =
        "Es obligatorio seleccionar un número de orden antes de continuar. Todos los pedidos deben estar asociados a una orden."

    fun normalizeOrderStatus(status: String?): String = when (status?.trim()?.lowercase()) {
        "processing", "en_proceso", "in_progress" -> "processing"
        "completed", "finalizada", "dispatched"   -> "completed"
        "with_issues", "con_inconvenientes", "rejected", "failed" -> "with_issues"
        "delayed", "demorada"                     -> "delayed"
        "cancelled", "canceled", "cancelada"      -> "cancelled"
        else                                      -> "pending"
    }

    fun orderStatusLabel(status: String?): String = when (normalizeOrderStatus(status)) {
        "pending"     -> "Pendiente"
        "processing"  -> "En proceso"
        "completed"   -> "Finalizada"
        "with_issues" -> "Con inconvenientes"
        "delayed"     -> "Demorada"
        "cancelled"   -> "Cancelada"
        else          -> status ?: "Pendiente"
    }

    fun orderStatusColor(status: String?): Int = when (normalizeOrderStatus(status)) {
        "pending"     -> 0xFF38BDF8.toInt() // celeste
        "processing"  -> 0xFFFBBF24.toInt() // amarillo
        "completed"   -> 0xFF4ADE80.toInt() // verde
        "with_issues" -> 0xFFF87171.toInt() // rojo
        "delayed"     -> 0xFFFB923C.toInt() // naranjo
        "cancelled"   -> 0xFF94A3B8.toInt() // gris
        else          -> 0xFF94A3B8.toInt()
    }

    fun workOrderStatusLabel(status: String?): String = when (status?.trim()?.lowercase()) {
        "por_asignar"    -> "Por asignar"
        "pending"        -> "Pendiente"
        "assigned"       -> "Asignado"
        "in_preparation" -> "En preparación"
        "in_progress"    -> "En proceso"
        "waiting_stock"  -> "Esperando stock"
        "dispatched"     -> "Despachado"
        "completed"      -> "Finalizado"
        "cancelled"      -> "Cancelado"
        else             -> status ?: "Pendiente"
    }

    fun requiresReasonForOrderStatus(status: String): Boolean =
        normalizeOrderStatus(status) in setOf("with_issues", "delayed", "cancelled")
}

data class DispatchPackageIn(
    val length: Double? = null,
    val width: Double? = null,
    val height: Double? = null,
    val weight: Double? = null
)

data class DispatchIn(
    val packages: List<DispatchPackageIn> = emptyList(),
    @SerializedName("total_weight") val totalWeight: Double? = null,
    @SerializedName("total_volume") val totalVolume: Double? = null,
    @SerializedName("packing_table_code") val packingTableCode: String? = null
)

// ─── Putaway ──────────────────────────────────────────────────────────────────

data class WarehouseLocationItem(
    val id: Int = 0,
    val code: String,
    val name: String = "",
    @SerializedName("location_type") val locationType: String = "rack",
    @SerializedName("zone_code")     val zoneCode: String? = null,
    @SerializedName("zone_name")     val zoneName: String? = null,
    val zone: String = "",
    val label: String,
    @SerializedName("total_units")   val totalUnits: Int = 0,
    @SerializedName("is_occupied")   val isOccupied: Boolean = false
)

data class PutawayRequest(
    val sku: String,
    val quantity: Int,
    val location: String,
    @SerializedName("source_location") val sourceLocation: String? = null,
    val notes: String? = null
)

data class PutawayResponse(
    val message: String,
    val sku: String,
    @SerializedName("product_name")            val productName: String,
    val quantity: Int,
    @SerializedName("previous_location")       val previousLocation: String? = null,
    @SerializedName("source_location")         val sourceLocation: String? = null,
    @SerializedName("new_location")            val newLocation: String,
    @SerializedName("location_total_quantity") val locationTotalQuantity: Int = 0,
    @SerializedName("stock_quantity")          val stockQuantity: Int,
    @SerializedName("reserved_qty")            val reservedQty: Int,
    @SerializedName("available_qty")           val availableQty: Int,
    @SerializedName("unlocated_qty")           val unlocatedQty: Int = 0,
    @SerializedName("location_stocks")         val locationStocks: List<ProductLocationItem> = emptyList()
)

// ─── Picking (local, sin endpoint real aun) ───────────────────────────────────

data class PickingItem(
    val sku: String,
    val productName: String,
    val quantity: Int,
    val location: String,
    val pickedQuantity: Int = 0
) {
    val isPicked: Boolean
        get() = pickedQuantity >= quantity
}
