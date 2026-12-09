package dev.example.k1.inventory

import dev.example.k1.RwFault
import org.springframework.stereotype.Service

class InventoryException(message: String, cause: Throwable? = null) : RuntimeException(message, cause)

@Service
class InventoryService {

    private val stock = mutableMapOf("sku-1" to 40, "sku-2" to 5, "sku-3" to 0)

    fun reserve(sku: String, quantity: Int): Int {
        if (RwFault.on("K1F011")) {
            try {
                emptyList<Int>().first()
            } catch (ex: NoSuchElementException) {
                throw InventoryException("K1F011: no reservation slot", ex)
            }
        }
        val onHand = stock[sku] ?: throw InventoryException("unknown sku $sku")
        if (onHand < quantity) {
            throw InventoryException("only $onHand of $sku left")
        }
        stock[sku] = onHand - quantity
        return onHand - quantity
    }

    fun restock(sku: String, quantity: Int): Int {
        val now = (stock[sku] ?: 0) + quantity
        stock[sku] = now
        return now
    }
}
