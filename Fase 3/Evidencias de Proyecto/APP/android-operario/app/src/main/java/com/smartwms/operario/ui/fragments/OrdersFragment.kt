// ui/fragments/OrdersFragment.kt
// Listado de Órdenes (ORD-XXXX), detalle completo, navegación hacia creación de pedidos
// con código precargado y actualización de los 6 estados oficiales.

package com.smartwms.operario.ui.fragments

import android.app.AlertDialog
import android.graphics.Color
import android.os.Bundle
import android.text.Editable
import android.text.TextWatcher
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.Toast
import androidx.fragment.app.Fragment
import androidx.fragment.app.activityViewModels
import androidx.navigation.fragment.findNavController
import androidx.recyclerview.widget.LinearLayoutManager
import com.smartwms.operario.R
import com.smartwms.operario.data.api.OrderDto
import com.smartwms.operario.data.api.OrderStatusUiHelper
import com.smartwms.operario.databinding.FragmentOrdersBinding
import com.smartwms.operario.ui.OrderTimeHelper
import com.smartwms.operario.ui.OrderViewModel
import com.smartwms.operario.ui.adapters.OrderAdapter

class OrdersFragment : Fragment() {

    private var _binding: FragmentOrdersBinding? = null
    private val binding get() = _binding!!

    private val orderVm: OrderViewModel by activityViewModels()
    private lateinit var orderAdapter: OrderAdapter

    private var statusFilter: String = ""
    private var searchQuery: String = ""
    private var pendingHighlightCode: String? = null

    private val statusFilterPairs = listOf(
        "" to "Todos",
        "pending" to "Pendiente",
        "processing" to "En proceso",
        "completed" to "Finalizada",
        "with_issues" to "Con inconvenientes",
        "delayed" to "Demorada",
        "cancelled" to "Cancelada"
    )

    override fun onCreateView(
        inflater: LayoutInflater, container: ViewGroup?, savedInstanceState: Bundle?
    ): View {
        _binding = FragmentOrdersBinding.inflate(inflater, container, false)
        return binding.root
    }

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)

        // Bloqueo estricto: un operario no puede consultar ni gestionar órdenes
        if (!orderVm.isSupervisorOrAdmin()) {
            Toast.makeText(requireContext(), "Acceso restringido a Supervisores.", Toast.LENGTH_SHORT).show()
            findNavController().popBackStack()
            return
        }

        pendingHighlightCode = arguments?.getString("highlightOrderCode")

        binding.btnBackOrders.setOnClickListener {
            if (!findNavController().popBackStack()) {
                findNavController().navigateUp()
            }
        }

        val canManageOrders = orderVm.currentUserRole.lowercase() in setOf("supervisor", "admin")
        binding.btnNewWoFromOrders.visibility = if (canManageOrders) View.VISIBLE else View.GONE
        binding.btnNewWoFromOrders.setOnClickListener {
            findNavController().navigate(R.id.createWorkOrderFragment)
        }

        orderAdapter = OrderAdapter(emptyList()) { order ->
            showOrderDetailDialog(order)
        }
        binding.rvOrdersList.layoutManager = LinearLayoutManager(requireContext())
        binding.rvOrdersList.adapter = orderAdapter

        // Filtro por estado (6 estados canónicos)
        val spinnerAdapter = ArrayAdapter(
            requireContext(),
            android.R.layout.simple_spinner_item,
            statusFilterPairs.map { it.second }
        )
        spinnerAdapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item)
        binding.spinnerOrderStatus.adapter = spinnerAdapter
        binding.spinnerOrderStatus.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, v: View?, pos: Int, id: Long) {
                statusFilter = statusFilterPairs.getOrNull(pos)?.first ?: ""
                applyFilters()
            }
            override fun onNothingSelected(parent: AdapterView<*>?) {}
        }

        binding.etOrdersSearch.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {
                searchQuery = s?.toString()?.trim().orEmpty()
                applyFilters()
            }
            override fun afterTextChanged(s: Editable?) {}
        })

        binding.btnRefreshOrdersScreen.setOnClickListener {
            orderVm.loadOrders()
        }

        orderVm.orders.observe(viewLifecycleOwner) { list ->
            applyFilters(list)
            val target = pendingHighlightCode
            if (!target.isNullOrBlank()) {
                val matched = list.find { it.externalOrderId.equals(target, ignoreCase = true) }
                if (matched != null) {
                    pendingHighlightCode = null
                    showOrderDetailDialog(matched)
                }
            }
        }

        orderVm.isLoading.observe(viewLifecycleOwner) { loading ->
            binding.progressOrdersScreen.visibility = if (loading) View.VISIBLE else View.GONE
        }

        orderVm.loadOrders()
    }

    private fun applyFilters(source: List<OrderDto>? = orderVm.orders.value) {
        val list = source ?: emptyList()
        val filtered = list.filter { o ->
            val stMatch = statusFilter.isBlank() ||
                OrderStatusUiHelper.normalizeOrderStatus(o.status) == statusFilter
            val qMatch = searchQuery.isBlank() ||
                o.externalOrderId.contains(searchQuery, ignoreCase = true) ||
                o.customerName.contains(searchQuery, ignoreCase = true) ||
                o.id.toString() == searchQuery
            stMatch && qMatch
        }

        orderAdapter.updateOrders(filtered)
        binding.layoutEmptyOrdersScreen.visibility = if (filtered.isEmpty()) View.VISIBLE else View.GONE
        binding.rvOrdersList.visibility = if (filtered.isEmpty()) View.GONE else View.VISIBLE
        binding.tvOrdersCountSub.text = "${filtered.size} orden(es) · Toca una orden para ver detalle"
    }

    private fun showOrderDetailDialog(order: OrderDto) {
        val normStatus = OrderStatusUiHelper.normalizeOrderStatus(order.status)
        val statusLabel = OrderStatusUiHelper.orderStatusLabel(order.status)
        val canManage = orderVm.currentUserRole.lowercase() in setOf("supervisor", "admin")

        val sb = StringBuilder()
        sb.append("Número de orden: ${order.externalOrderId} (#${order.id})\n")
        sb.append("Cliente: ${order.customerName}\n")
        sb.append("Estado: $statusLabel\n")
        if (!order.statusReason.isNullOrBlank()) {
            sb.append("Motivo: ${order.statusReason}\n")
        }
        sb.append("Recibida: ${OrderTimeHelper.formatLocalDateTime(order.receivedAt)}\n")
        if (!order.completedAt.isNullOrBlank()) {
            sb.append("Finalizada: ${OrderTimeHelper.formatLocalDateTime(order.completedAt)}\n")
        }

        sb.append("\nProductos (${order.items.size}):\n")
        if (order.items.isEmpty()) {
            sb.append("  • Sin productos registrados\n")
        } else {
            order.items.forEach { it ->
                sb.append("  • ${it.sku} — ${it.productName ?: it.sku} (x${it.quantity})\n")
            }
        }

        sb.append("\nPedidos vinculados (${order.workOrders.size}):\n")
        if (order.workOrders.isEmpty()) {
            sb.append("  • Aún no tiene pedidos asociados\n")
        } else {
            order.workOrders.forEach { wo ->
                val woSt = OrderStatusUiHelper.workOrderStatusLabel(wo.status)
                sb.append("  • ${wo.orderNumber} [$woSt] · ${wo.totalUnits} uds\n")
            }
        }

        val builder = AlertDialog.Builder(requireContext())
            .setTitle("Orden ${order.externalOrderId}")
            .setMessage(sb.toString().trim())
            .setNegativeButton("Cerrar", null)

        if (canManage) {
            if (normStatus != "cancelled" && normStatus != "completed") {
                builder.setPositiveButton("➕ Crear Pedido (${order.externalOrderId})") { _, _ ->
                    val args = Bundle().apply {
                        putString("prefillOrderCode", order.externalOrderId)
                    }
                    findNavController().navigate(R.id.createWorkOrderFragment, args)
                }
            } else {
                builder.setPositiveButton("🔓 Reabrir Orden") { _, _ ->
                    showReasonDialog(
                        title = "Reabrir ${order.externalOrderId}",
                        message = "Ingresa el motivo obligatorio para reabrir esta orden:"
                    ) { reason ->
                        orderVm.reopenOrder(
                            orderId = order.id,
                            reason = reason,
                            onSuccess = {
                                Toast.makeText(requireContext(), "✅ Orden ${it.externalOrderId} reabierta", Toast.LENGTH_SHORT).show()
                                orderVm.loadOrders()
                            },
                            onError = { err ->
                                Toast.makeText(requireContext(), "❌ $err", Toast.LENGTH_LONG).show()
                            }
                        )
                    }
                }
            }

            builder.setNeutralButton("Cambiar estado") { _, _ ->
                showChangeOrderStatusDialog(order)
            }
        }

        builder.show()
    }

    private fun showChangeOrderStatusDialog(order: OrderDto) {
        val options = listOf(
            "pending" to "Pendiente",
            "processing" to "En proceso",
            "completed" to "Finalizada",
            "with_issues" to "Con inconvenientes (requiere motivo)",
            "delayed" to "Demorada (requiere motivo)",
            "cancelled" to "Cancelada (requiere motivo)"
        )
        val labels = options.map { it.second }.toTypedArray()

        AlertDialog.Builder(requireContext())
            .setTitle("Estado de ${order.externalOrderId}")
            .setItems(labels) { _, which ->
                val targetStatus = options[which].first
                if (OrderStatusUiHelper.requiresReasonForOrderStatus(targetStatus)) {
                    showReasonDialog(
                        title = "Motivo obligatorio",
                        message = "Describe el motivo para cambiar ${order.externalOrderId} a \"${OrderStatusUiHelper.orderStatusLabel(targetStatus)}\":"
                    ) { reason ->
                        applyOrderStatusChange(order.id, targetStatus, reason)
                    }
                } else {
                    applyOrderStatusChange(order.id, targetStatus, null)
                }
            }
            .setNegativeButton("Cancelar", null)
            .show()
    }

    private fun applyOrderStatusChange(orderId: Int, targetStatus: String, reason: String?) {
        orderVm.updateOrderStatus(
            orderId = orderId,
            newStatus = targetStatus,
            reason = reason,
            onSuccess = { updated ->
                Toast.makeText(
                    requireContext(),
                    "✅ ${updated.externalOrderId} → ${OrderStatusUiHelper.orderStatusLabel(updated.status)}",
                    Toast.LENGTH_SHORT
                ).show()
                orderVm.loadOrders()
            },
            onError = { err ->
                AlertDialog.Builder(requireContext())
                    .setTitle("⚠️ No se pudo actualizar estado")
                    .setMessage(err)
                    .setPositiveButton("OK", null)
                    .show()
            }
        )
    }

    private fun showReasonDialog(title: String, message: String, onConfirm: (String) -> Unit) {
        val input = EditText(requireContext()).apply {
            hint = "Ingresa el motivo obligatorio..."
            setTextColor(Color.WHITE)
            setHintTextColor(Color.GRAY)
        }
        val container = FrameLayout(requireContext()).apply {
            val lp = FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            )
            lp.setMargins(48, 16, 48, 8)
            input.layoutParams = lp
            addView(input)
        }
        AlertDialog.Builder(requireContext())
            .setTitle(title)
            .setMessage(message)
            .setView(container)
            .setPositiveButton("Confirmar") { _, _ ->
                val text = input.text.toString().trim()
                if (text.isEmpty()) {
                    Toast.makeText(requireContext(), "El motivo es obligatorio.", Toast.LENGTH_SHORT).show()
                } else {
                    onConfirm(text)
                }
            }
            .setNegativeButton("Cancelar", null)
            .show()
    }

    override fun onResume() {
        super.onResume()
        orderVm.loadOrders()
    }

    override fun onDestroyView() {
        super.onDestroyView()
        _binding = null
    }
}
