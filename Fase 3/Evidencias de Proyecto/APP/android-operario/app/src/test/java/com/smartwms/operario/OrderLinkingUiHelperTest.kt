package com.smartwms.operario

import com.smartwms.operario.data.api.OrderStatusUiHelper
import com.smartwms.operario.data.api.WorkOrder
import com.smartwms.operario.data.api.WorkOrderItem
import org.junit.Assert.*
import org.junit.Test

class OrderLinkingUiHelperTest {

    @Test
    fun normalizesCanonicalAndLegacyOrderStatuses() {
        assertEquals("pending", OrderStatusUiHelper.normalizeOrderStatus("pending"))
        assertEquals("pending", OrderStatusUiHelper.normalizeOrderStatus("received"))
        assertEquals("processing", OrderStatusUiHelper.normalizeOrderStatus("processing"))
        assertEquals("completed", OrderStatusUiHelper.normalizeOrderStatus("completed"))
        assertEquals("with_issues", OrderStatusUiHelper.normalizeOrderStatus("with_issues"))
        assertEquals("with_issues", OrderStatusUiHelper.normalizeOrderStatus("rejected"))
        assertEquals("delayed", OrderStatusUiHelper.normalizeOrderStatus("delayed"))
        assertEquals("cancelled", OrderStatusUiHelper.normalizeOrderStatus("cancelled"))
    }

    @Test
    fun returnsSpanishLabelsForAllSixStates() {
        assertEquals("Pendiente", OrderStatusUiHelper.orderStatusLabel("pending"))
        assertEquals("En proceso", OrderStatusUiHelper.orderStatusLabel("processing"))
        assertEquals("Finalizada", OrderStatusUiHelper.orderStatusLabel("completed"))
        assertEquals("Con inconvenientes", OrderStatusUiHelper.orderStatusLabel("with_issues"))
        assertEquals("Demorada", OrderStatusUiHelper.orderStatusLabel("delayed"))
        assertEquals("Cancelada", OrderStatusUiHelper.orderStatusLabel("cancelled"))
    }

    @Test
    fun enforcesMandatoryReasonOnlyForSpecialOrderStates() {
        assertTrue(OrderStatusUiHelper.requiresReasonForOrderStatus("with_issues"))
        assertTrue(OrderStatusUiHelper.requiresReasonForOrderStatus("delayed"))
        assertTrue(OrderStatusUiHelper.requiresReasonForOrderStatus("cancelled"))
        assertFalse(OrderStatusUiHelper.requiresReasonForOrderStatus("pending"))
        assertFalse(OrderStatusUiHelper.requiresReasonForOrderStatus("processing"))
        assertFalse(OrderStatusUiHelper.requiresReasonForOrderStatus("completed"))
    }

    @Test
    fun treatsPendingAndInPreparationAsActiveForPicking() {
        fun sampleWo(status: String) = WorkOrder(
            id = 1,
            orderNumber = "WO-0001",
            status = status,
            createdByEmail = "sup@smartwms.com",
            assignedOperarioEmail = "op@smartwms.com",
            dispatchedByEmail = null,
            createdAt = "2026-12-01T10:00:00Z",
            dispatchedAt = null,
            cancelledAt = null,
            totalWeight = null,
            totalVolume = null,
            packagesCount = 1,
            items = listOf(WorkOrderItem(1, "SKU-001", "Teclado", 2)),
            sourceOrderId = 42,
            sourceOrderCode = "ORD-0042"
        )

        assertTrue(sampleWo("pending").isActiveForPicking())
        assertTrue(sampleWo("assigned").isActiveForPicking())
        assertTrue(sampleWo("in_preparation").isActiveForPicking())
        assertTrue(sampleWo("in_progress").isActiveForPicking())
        assertFalse(sampleWo("dispatched").isActiveForPicking())
        assertFalse(sampleWo("cancelled").isActiveForPicking())
    }
}
