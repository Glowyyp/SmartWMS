// ui/adapters/OrderAdapter.kt
package com.smartwms.operario.ui.adapters

import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import androidx.recyclerview.widget.RecyclerView
import com.smartwms.operario.data.api.OrderDto
import com.smartwms.operario.data.api.OrderStatusUiHelper
import com.smartwms.operario.databinding.ItemOrderBinding
import com.smartwms.operario.ui.OrderTimeHelper
import java.util.Locale

class OrderAdapter(
    private var orders: List<OrderDto>,
    private val onClick: (OrderDto) -> Unit
) : RecyclerView.Adapter<OrderAdapter.ViewHolder>() {

    inner class ViewHolder(private val binding: ItemOrderBinding) :
        RecyclerView.ViewHolder(binding.root) {

        fun bind(order: OrderDto) {
            binding.tvOrderCode.text = order.externalOrderId
            binding.tvOrderCustomer.text = order.customerName.ifBlank { "Cliente" }

            val statusLabel = OrderStatusUiHelper.orderStatusLabel(order.status)
            val statusColor = OrderStatusUiHelper.orderStatusColor(order.status)
            binding.tvOrderStatusBadge.text = statusLabel
            binding.tvOrderStatusBadge.setTextColor(statusColor)

            val totalFormatted = String.format(Locale.US, "$%.2f", order.total)
            binding.tvOrderMeta.text =
                "Pedidos: ${order.workOrdersCompletedCount}/${order.workOrdersCount}  ·  " +
                "${order.items.size} SKU(s)  ·  $totalFormatted"

            if (!order.statusReason.isNullOrBlank()) {
                binding.tvOrderReason.visibility = View.VISIBLE
                binding.tvOrderReason.text = "Motivo: ${order.statusReason}"
            } else {
                binding.tvOrderReason.visibility = View.GONE
            }

            binding.tvOrderDate.text = "📅 ${OrderTimeHelper.formatLocalDateTime(order.receivedAt)}"
            binding.root.setOnClickListener { onClick(order) }
        }
    }

    fun updateOrders(newOrders: List<OrderDto>) {
        orders = newOrders
        notifyDataSetChanged()
    }

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): ViewHolder =
        ViewHolder(ItemOrderBinding.inflate(LayoutInflater.from(parent.context), parent, false))

    override fun onBindViewHolder(holder: ViewHolder, position: Int) =
        holder.bind(orders[position])

    override fun getItemCount() = orders.size
}
