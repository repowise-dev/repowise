package dev.example.k1

import java.io.IOException
import java.nio.file.Files
import java.nio.file.Path

/**
 * Arms planted faults for the error corpus: a fault fires only while the trigger file
 * names it. Inert otherwise.
 */
object RwFault {

    fun on(id: String): Boolean {
        val path = System.getenv("RW_FAULT_FILE") ?: "/tmp/rw_fault"
        return try {
            id == Files.readString(Path.of(path)).trim()
        } catch (ex: IOException) {
            false
        }
    }
}
