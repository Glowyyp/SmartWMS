// data/api/ApiService.kt
// Interfaz Retrofit que define los endpoints de SmartWMS

package com.smartwms.operario.data.api

import retrofit2.Response
import retrofit2.http.*

interface ApiService {

    // ── Autenticacion ─────────────────────────────────────────────────────────
    @FormUrlEncoded
    @POST("api/auth/login")
    suspend fun login(
        @Field("username") username: String,
        @Field("password") password: String
    ): Response<LoginResponse>

    @POST("api/auth/mfa/verify")
    suspend fun mfaVerify(
        @Body request: MfaVerifyRequest
    ): Response<LoginResponse>

    @POST("api/auth/mfa/activate")
    suspend fun mfaActivate(
        @Body request: MfaActivateRequest,
        @Header("Authorization") token: String? = null
    ): Response<LoginResponse>

    @POST("api/auth/mfa/recover")
    suspend fun mfaRecover(
        @Body request: MfaRecoverRequest
    ): Response<LoginResponse>

    @POST("api/auth/mfa/setup")
    suspend fun mfaSetup(
        @Header("Authorization") token: String
    ): Response<MfaSetupResponse>

    @GET("api/auth/mfa/status")
    suspend fun getMfaStatus(
        @Header("Authorization") token: String
    ): Response<MfaStatusResponse>

    @POST("api/auth/logout")
    suspend fun logout(
        @Header("Authorization") token: String
    ): Response<Unit>

    @POST("api/auth/heartbeat")
    suspend fun heartbeat(
        @Header("Authorization") token: String
    ): Response<Unit>


    // ── Inventario ────────────────────────────────────────────────────────────
    // Incluye warehouse_location para mostrar la zona de cada SKU al operario
    @GET("api/v1/inventory")
    suspend fun getInventory(
        @Header("Authorization") token: String
    ): Response<List<Product>>

    @GET("api/v1/inventory/locations")
    suspend fun getWarehouseLocations(
        @Header("Authorization") token: String
    ): Response<List<WarehouseLocationItem>>

    @POST("api/v1/inventory/putaway")
    suspend fun registerPutaway(
        @Header("Authorization") token: String,
        @Body request: PutawayRequest
    ): Response<PutawayResponse>

    // ── Órdenes (ORD-XXXX) ────────────────────────────────────────────────────

    @GET("api/v1/orders")
    suspend fun getOrders(
        @Header("Authorization") token: String,
        @Query("status") status: String? = null,
        @Query("limit") limit: Int = 100,
        @Query("q") query: String? = null
    ): Response<List<OrderDto>>

    @GET("api/v1/orders/{id}")
    suspend fun getOrder(
        @Header("Authorization") token: String,
        @Path("id") orderId: Int
    ): Response<OrderDto>

    @PATCH("api/v1/orders/{id}/status")
    suspend fun updateOrderStatus(
        @Header("Authorization") token: String,
        @Path("id") orderId: Int,
        @Body request: OrderStatusUpdateRequest
    ): Response<OrderDto>

    @POST("api/v1/orders/{id}/reopen")
    suspend fun reopenOrder(
        @Header("Authorization") token: String,
        @Path("id") orderId: Int,
        @Body request: OrderReopenRequest
    ): Response<OrderDto>

    @POST("api/v1/orders/prepare-work-order")
    suspend fun prepareWorkOrder(
        @Header("Authorization") token: String,
        @Body request: PrepareWorkOrderRequest
    ): Response<PrepareWorkOrderResponse>

    // ── Work Orders (Pedidos de Bodega) ───────────────────────────────────────

    /**
     * Lista pedidos filtrados por estado y/o por el email del operario asignado.
     */
    @GET("api/v1/work-orders")
    suspend fun getWorkOrders(
        @Header("Authorization") token: String,
        @Query("status") status: String? = null,
        @Query("assigned_to") assignedTo: String? = null
    ): Response<List<WorkOrder>>

    @GET("api/v1/work-orders/operarios")
    suspend fun getOperarios(
        @Header("Authorization") token: String
    ): Response<List<OperarioDto>>

    @POST("api/v1/work-orders")
    suspend fun createWorkOrder(
        @Header("Authorization") token: String,
        @Body request: WorkOrderCreateRequest
    ): Response<WorkOrder>

    @POST("api/v1/work-orders/{id}/start-preparation")
    suspend fun startWorkOrderPreparation(
        @Header("Authorization") token: String,
        @Path("id") orderId: Int
    ): Response<WorkOrder>

    /**
     * Despacha un pedido: descuenta el stock físico, lo marca como 'dispatched'
     * y sincroniza automáticamente el estado de la orden asociada.
     */
    @POST("api/v1/work-orders/{id}/dispatch")
    suspend fun dispatchWorkOrder(
        @Header("Authorization") token: String,
        @Path("id") orderId: Int,
        @Body payload: DispatchIn? = null
    ): Response<WorkOrder>

    @POST("api/v1/work-orders/{id}/cancel")
    suspend fun cancelWorkOrder(
        @Header("Authorization") token: String,
        @Path("id") orderId: Int,
        @Body payload: CancelWorkOrderRequest = CancelWorkOrderRequest()
    ): Response<WorkOrder>

    // ── Chat (bot en puerto 8000) ─────────────────────────────────────────────
    @POST("api/chat")
    suspend fun sendChat(
        @Header("Authorization") token: String,
        @Body request: ChatRequest
    ): Response<ChatResponse>
}
