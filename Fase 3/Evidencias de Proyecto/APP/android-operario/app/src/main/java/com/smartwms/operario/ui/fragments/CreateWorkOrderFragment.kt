// ui/fragments/CreateWorkOrderFragment.kt
// Creación de Pedido (WorkOrder) en móvil con vinculación OBLIGATORIA a una Orden (ORD-XXXX).

package com.smartwms.operario.ui.fragments

import android.app.AlertDialog
import android.graphics.Color
import android.os.Bundle
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.ArrayAdapter
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.fragment.app.Fragment
import androidx.fragment.app.activityViewModels
import androidx.navigation.fragment.findNavController
import com.smartwms.operario.data.api.OperarioDto
import com.smartwms.operario.data.api.OrderStatusUiHelper
import com.smartwms.operario.data.api.Product
import com.smartwms.operario.data.api.WorkOrderCreateRequest
import com.smartwms.operario.data.api.WorkOrderItemInDto
import com.smartwms.operario.databinding.FragmentCreateWorkOrderBinding
import com.smartwms.operario.ui.OrderViewModel
import com.smartwms.operario.ui.adapters.SkuAutocompleteAdapter

class CreateWorkOrderFragment : Fragment() {

    private var _binding: FragmentCreateWorkOrderBinding? = null
    private val binding get() = _binding!!

    private val orderVm: OrderViewModel by activityViewModels()

    private data class DraftLine(
        val sku: String,
        val productName: String,
        var quantity: Int,
        val availableQty: Int
    )

    private var linkedOrderId: Int? = null
    private var linkedOrderCode: String? = null
    private var linkedOrderCustomer: String? = null

    private val lines = mutableListOf<DraftLine>()
    private var operariosList: List<OperarioDto> = emptyList()
    private var selectedProductForAdd: Product? = null
    private var skuAdapter: SkuAutocompleteAdapter? = null

    override fun onCreateView(
        inflater: LayoutInflater, container: ViewGroup?, savedInstanceState: Bundle?
    ): View {
        _binding = FragmentCreateWorkOrderBinding.inflate(inflater, container, false)
        return binding.root
    }

    override fun onViewCreated(view: View, savedInstanceState: Bundle?) {
        super.onViewCreated(view, savedInstanceState)

        // Bloqueo estricto: un operario no puede crear pedidos ni órdenes
        if (!orderVm.isSupervisorOrAdmin()) {
            Toast.makeText(requireContext(), "Acceso restringido a Supervisores.", Toast.LENGTH_SHORT).show()
            findNavController().popBackStack()
            return
        }

        binding.btnBackCreateWo.setOnClickListener {
            if (!findNavController().popBackStack()) {
                findNavController().navigateUp()
            }
        }

        binding.btnValidateOrder.setOnClickListener {
            validateAndLoadOrder()
        }

        binding.btnAddWoItem.setOnClickListener {
            addManualProductLine()
        }

        binding.btnConfirmCreateWo.setOnClickListener {
            confirmCreateWorkOrder()
        }

        orderVm.inventoryMap.observe(viewLifecycleOwner) { map ->
            val products = map.values.filter { it.availableQty > 0 }.sortedBy { it.sku }
            skuAdapter = SkuAutocompleteAdapter(requireContext(), products)
            binding.actvWoSkuSearch.setAdapter(skuAdapter)
            binding.actvWoSkuSearch.setOnItemClickListener { _, _, position, _ ->
                val picked = skuAdapter?.getItem(position)
                if (picked != null) {
                    selectedProductForAdd = picked
                    binding.actvWoSkuSearch.setText("${picked.sku} — ${picked.productName}", false)
                }
            }
        }

        orderVm.operarios.observe(viewLifecycleOwner) { ops ->
            operariosList = ops ?: emptyList()
            val labels = mutableListOf("Sin asignar (Por asignar)")
            labels.addAll(operariosList.map { "${it.fullName ?: it.email} (${it.email})" })
            val adapter = ArrayAdapter(requireContext(), android.R.layout.simple_spinner_item, labels)
            adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item)
            binding.spinnerWoOperario.adapter = adapter
        }

        orderVm.isLoading.observe(viewLifecycleOwner) { loading ->
            binding.progressCreateWo.visibility = if (loading) View.VISIBLE else View.GONE
            binding.btnConfirmCreateWo.isEnabled = !loading
            binding.btnValidateOrder.isEnabled = !loading
        }

        orderVm.refreshInventory()
        orderVm.loadOperarios()

        // Si navegamos desde una orden (ORD-XXXX), precargar y validar automáticamente
        val prefill = arguments?.getString("prefillOrderCode")?.trim()
        if (!prefill.isNullOrBlank()) {
            binding.etSourceOrderRef.setText(prefill)
            validateAndLoadOrder()
        }
    }

    private fun ensureLinkedOrder(): Boolean {
        if (linkedOrderId != null) return true
        AlertDialog.Builder(requireContext())
            .setTitle("⚠️ Número de orden obligatorio")
            .setMessage(OrderStatusUiHelper.MANDATORY_ORDER_LINK_MESSAGE)
            .setPositiveButton("Entendido", null)
            .show()
        return false
    }

    private fun validateAndLoadOrder() {
        val ref = binding.etSourceOrderRef.text.toString().trim()
        if (ref.isEmpty()) {
            ensureLinkedOrder()
            return
        }

        binding.tvOrderLookupErrorMob.visibility = View.GONE

        orderVm.prepareWorkOrderFromOrder(
            orderRef = ref,
            existingQuantities = emptyMap(),
            onSuccess = { res ->
                linkedOrderId = res.orderId
                linkedOrderCode = res.externalOrderId
                linkedOrderCustomer = res.customerName
                binding.etSourceOrderRef.setText(res.externalOrderId)

                binding.tvLinkedOrderStatus.text =
                    "✓ Orden vinculada: ${res.externalOrderId} — ${res.customerName}"
                binding.tvLinkedOrderStatus.setTextColor(0xFF4ade80.toInt())

                if (!res.ok) {
                    val missing = res.insufficientItems.joinToString("\n") {
                        "• ${it.sku} (${it.productName}): req. ${it.requested}, disp. ${it.available}"
                    }
                    binding.tvOrderLookupErrorMob.visibility = View.VISIBLE
                    binding.tvOrderLookupErrorMob.text =
                        (res.errorMessage ?: "Falta de stock en algunos productos:") +
                        if (missing.isNotBlank()) "\n$missing" else ""
                } else {
                    lines.clear()
                    res.items.forEach { item ->
                        lines.add(
                            DraftLine(
                                sku = item.sku,
                                productName = item.productName,
                                quantity = item.quantity,
                                availableQty = item.availableQty
                            )
                        )
                    }
                    renderLines()
                    Toast.makeText(
                        requireContext(),
                        "✅ Orden ${res.externalOrderId} cargada (${lines.size} SKU)",
                        Toast.LENGTH_SHORT
                    ).show()
                }
            },
            onError = { err ->
                linkedOrderId = null
                linkedOrderCode = null
                binding.tvLinkedOrderStatus.text =
                    "⚠️ Debes validar una orden antes de agregar productos y confirmar."
                binding.tvLinkedOrderStatus.setTextColor(0xFFfbbf24.toInt())
                binding.tvOrderLookupErrorMob.visibility = View.VISIBLE
                binding.tvOrderLookupErrorMob.text = err
            }
        )
    }

    private fun addManualProductLine() {
        if (!ensureLinkedOrder()) return

        val rawQuery = binding.actvWoSkuSearch.text.toString().trim()
        val productsMap = orderVm.inventoryMap.value ?: emptyMap()
        val prod = selectedProductForAdd
            ?: productsMap[rawQuery.uppercase()]
            ?: productsMap.values.firstOrNull {
                it.sku.equals(rawQuery, ignoreCase = true) ||
                it.productName.equals(rawQuery, ignoreCase = true) ||
                rawQuery.startsWith(it.sku, ignoreCase = true)
            }

        if (prod == null) {
            Toast.makeText(requireContext(), "Selecciona un producto válido por SKU o nombre.", Toast.LENGTH_SHORT).show()
            return
        }
        val qty = binding.etWoItemQty.text.toString().toIntOrNull() ?: 0
        if (qty <= 0) {
            Toast.makeText(requireContext(), "Ingresa una cantidad mayor a 0.", Toast.LENGTH_SHORT).show()
            return
        }
        if (qty > prod.availableQty) {
            Toast.makeText(requireContext(), "Stock disponible insuficiente (${prod.availableQty} uds).", Toast.LENGTH_SHORT).show()
            return
        }

        val existing = lines.find { it.sku == prod.sku }
        if (existing != null) {
            val combined = existing.quantity + qty
            if (combined > prod.availableQty) {
                Toast.makeText(requireContext(), "Excede stock disponible (${prod.availableQty} uds).", Toast.LENGTH_SHORT).show()
                return
            }
            existing.quantity = combined
        } else {
            lines.add(DraftLine(prod.sku, prod.productName, qty, prod.availableQty))
        }

        selectedProductForAdd = null
        binding.actvWoSkuSearch.setText("")
        binding.etWoItemQty.setText("1")
        renderLines()
    }

    private fun renderLines() {
        binding.llWoItemsList.removeAllViews()
        binding.tvWoItemsEmpty.visibility = if (lines.isEmpty()) View.VISIBLE else View.GONE

        lines.forEachIndexed { idx, line ->
            val row = LinearLayout(requireContext()).apply {
                orientation = LinearLayout.HORIZONTAL
                setPadding(10, 10, 10, 10)
            }
            val tvInfo = TextView(requireContext()).apply {
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
                text = "${line.sku} — ${line.productName} (x${line.quantity})"
                setTextColor(Color.parseColor("#e2e8f0"))
                textSize = 13f
            }
            val tvRemove = TextView(requireContext()).apply {
                text = "✕"
                setTextColor(Color.parseColor("#f87171"))
                textSize = 15f
                setPadding(16, 4, 8, 4)
                setOnClickListener {
                    lines.removeAt(idx)
                    renderLines()
                }
            }
            row.addView(tvInfo)
            row.addView(tvRemove)
            binding.llWoItemsList.addView(row)
        }
    }

    private fun confirmCreateWorkOrder() {
        if (!ensureLinkedOrder()) return
        val orderId = linkedOrderId ?: return

        if (lines.isEmpty()) {
            Toast.makeText(requireContext(), "Agrega al menos un producto al pedido.", Toast.LENGTH_SHORT).show()
            return
        }

        val opIdx = binding.spinnerWoOperario.selectedItemPosition
        val selectedOp = if (opIdx > 0) operariosList.getOrNull(opIdx - 1) else null

        val req = WorkOrderCreateRequest(
            sourceOrderId = orderId,
            sourceOrderCode = linkedOrderCode,
            items = lines.map { WorkOrderItemInDto(sku = it.sku, quantity = it.quantity) },
            assignedOperarioId = selectedOp?.id,
            assignedOperarioEmail = selectedOp?.email
        )

        orderVm.createWorkOrderLinked(
            request = req,
            onSuccess = { created ->
                Toast.makeText(
                    requireContext(),
                    "✅ Pedido ${created.orderNumber} creado para orden ${created.sourceOrderCode ?: linkedOrderCode}",
                    Toast.LENGTH_LONG
                ).show()
                if (!findNavController().popBackStack()) {
                    findNavController().navigateUp()
                }
            },
            onError = { err ->
                AlertDialog.Builder(requireContext())
                    .setTitle("❌ No se pudo crear el pedido")
                    .setMessage(err)
                    .setPositiveButton("OK", null)
                    .show()
            }
        )
    }

    override fun onDestroyView() {
        super.onDestroyView()
        _binding = null
    }
}
