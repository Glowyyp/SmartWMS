// ui/fragments/OrderDetailFragment.kt
package com.smartwms.operario.ui.fragments

import android.os.Bundle
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.TextView
import androidx.fragment.app.Fragment
import androidx.fragment.app.activityViewModels
import androidx.navigation.fragment.findNavController
import com.smartwms.operario.R
import com.smartwms.operario.data.api.OrderStatusUiHelper
import com.smartwms.operario.databinding.FragmentOrderDetailBinding
import com.smartwms.operario.ui.OrderTimeHelper
import com.smartwms.operario.ui.OrderViewModel
import java.text.SimpleDateFormat
import java.util.Locale

class OrderDetailFragment : Fragment() {

    private var _binding: FragmentOrderDetailBinding? = null
    private val binding get() = _binding!!

    private val orderVm: OrderViewModel by activityViewModels()

    override fun onCreateView(
        inflater: LayoutInflater, container: ViewGroup?, savedInstanceState: Bundle?
    ): View {
        _binding = FragmentOrderDetailBinding.inflate(inflater, container, false)
        return binding.root
    }

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)

        binding.btnBackHistorial.setOnClickListener {
            if (!findNavController().popBackStack()) {
                findNavController().navigateUp()
            }
        }

        val orderIdArg = arguments?.getInt("orderId") ?: return
        
        orderVm.allOrders.observe(viewLifecycleOwner) { orders ->
            val order = orders.find { it.id == orderIdArg }
            if (order != null) {
                binding.tvDetailTitle.text = "Pedido ${order.orderNumber}"
                binding.tvDetailWoNumber.text = order.orderNumber

                val srcCode = order.sourceOrderCode
                if (!srcCode.isNullOrBlank()) {
                    if (orderVm.isSupervisorOrAdmin()) {
                        binding.tvDetailSourceOrder.text = "$srcCode ↗"
                        binding.tvDetailSourceOrder.setTextColor(0xFF7DD3FC.toInt())
                        binding.tvDetailSourceOrder.setOnClickListener {
                            val bundle = Bundle().apply { putString("highlightOrderCode", srcCode) }
                            findNavController().navigate(R.id.ordersFragment, bundle)
                        }
                    } else {
                        // Operario solo ve la referencia del código, sin acceso al módulo de órdenes
                        binding.tvDetailSourceOrder.text = srcCode
                        binding.tvDetailSourceOrder.setTextColor(0xFF94A3B8.toInt())
                        binding.tvDetailSourceOrder.setOnClickListener(null)
                    }
                } else {
                    binding.tvDetailSourceOrder.text = "Histórico"
                    binding.tvDetailSourceOrder.setTextColor(0xFF64748B.toInt())
                    binding.tvDetailSourceOrder.setOnClickListener(null)
                }

                val respEmail = order.dispatchedByEmail ?: order.assignedOperarioEmail ?: order.createdByEmail ?: "Sin asignar"
                binding.tvDetailResponsible.text = "Responsable: $respEmail"

                // Estado
                when (order.status) {
                    "dispatched" -> {
                        binding.tvDetailStatus.text = "✅ Completado / Despachado"
                        binding.tvDetailStatus.setTextColor(0xFF4ade80.toInt())
                    }
                    "cancelled" -> {
                        binding.tvDetailStatus.text = "❌ Cancelado"
                        binding.tvDetailStatus.setTextColor(0xFFf87171.toInt())
                    }
                    else -> {
                        binding.tvDetailStatus.text = "● ${OrderStatusUiHelper.workOrderStatusLabel(order.status)}"
                        binding.tvDetailStatus.setTextColor(0xFFfbbf24.toInt())
                    }
                }

                if (!order.cancellationReason.isNullOrBlank()) {
                    binding.tvDetailCancelReason.visibility = View.VISIBLE
                    binding.tvDetailCancelReason.text = "Motivo cancelación: ${order.cancellationReason}"
                } else {
                    binding.tvDetailCancelReason.visibility = View.GONE
                }

                binding.tvDetailCreated.text = formatDateTime(order.createdAt)
                binding.tvDetailFinished.text = formatDateTime(order.dispatchedAt)

                // Resumen Logístico
                if (order.totalWeight != null || order.totalVolume != null) {
                    binding.llLogisticSummary.visibility = View.VISIBLE
                    binding.tvDetailWeight.text = "Peso Total: ${order.totalWeight ?: "0.0"} kg"
                    binding.tvDetailVolume.text = "Volumen Estimado: ${order.totalVolume ?: "0.0"} cm³"
                    binding.tvDetailPackages.text = "Bultos: ${order.packagesCount ?: 1}"
                } else {
                    binding.llLogisticSummary.visibility = View.GONE
                }

                // Renderizar productos
                binding.llDetailProducts.removeAllViews()
                order.items.forEach { item ->
                    val textView = TextView(requireContext()).apply {
                        text = "• ${item.productName} (x${item.quantity})"
                        textSize = 14f
                        setTextColor(0xFFe2e8f0.toInt())
                        setPadding(16, 12, 16, 12)
                    }
                    binding.llDetailProducts.addView(textView)
                }

                binding.tvDetailTotal.text = "Total de productos: ${order.items.size}"
            }
        }
    }

    private fun formatDateTime(dateStr: String?): String {
        return OrderTimeHelper.formatLocalDateTime(dateStr)
    }

    override fun onDestroyView() {
        super.onDestroyView()
        _binding = null
    }
}
