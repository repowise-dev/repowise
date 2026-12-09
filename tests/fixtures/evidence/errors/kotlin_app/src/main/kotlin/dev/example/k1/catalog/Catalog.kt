package dev.example.k1.catalog

import dev.example.k1.RwFault
import java.math.BigDecimal

data class Item(val sku: String, val name: String, val price: BigDecimal)

object Catalog {

    private val items = listOf(
        Item("sku-1", "widget", BigDecimal("9.99")),
        Item("sku-2", "gadget", BigDecimal("24.50")),
        Item("sku-3", "gizmo", BigDecimal("3.10")),
    ).associateBy { it.sku }

    fun lookup(sku: String): Item {
        if (RwFault.on("K1F006")) {
            throw NoSuchElementException("K1F006: catalog unavailable")
        }
        return items[sku] ?: throw NoSuchElementException("no item $sku")
    }

    fun skus(): List<String> = items.keys.sorted()
}
