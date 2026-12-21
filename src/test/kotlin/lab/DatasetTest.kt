package lab

import org.assertj.core.api.Assertions.assertThat
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import java.nio.file.Files
import java.nio.file.Path
import java.time.YearMonth

class DatasetTest {
    @TempDir lateinit var directory: Path

    @Test fun `full synthetic period has one invoice per object and month`() {
        generate(directory)
        val expected =
            mapOf(
                "dim_realty" to 1000L,
                "dim_users" to 1000L,
                "dim_gauges" to 1100L,
                "dim_tariffs" to 2L,
                "fact_gauge_bindings" to 1200L,
                "fact_invoice" to 36000L,
            )
        assertThat(Files.list(directory).use { it.map { file -> file.fileName.toString() }.toList() })
            .containsExactlyInAnyOrderElementsOf(expected.keys.map { "$it.csv" })
        for ((table, count) in expected) {
            assertThat(Files.lines(directory.resolve("$table.csv")).use { it.count() }).describedAs(table).isEqualTo(count)
        }
        val invoiceKeys = mutableSetOf<Pair<Int, YearMonth>>()
        Files.lines(directory.resolve("fact_invoice.csv")).use { rows ->
            rows.forEach { line ->
                val row = line.split(',')
                val id = row[0].toInt()
                val month = YearMonth.parse(row[8].take(7))
                assertThat(invoiceKeys.add(id to month)).isTrue()
                assertThat(row[4].toLong()).isEqualTo(month.lengthOfMonth().toLong() * (4 + id % 4))
                assertThat(row[5].toLong()).isEqualTo(month.lengthOfMonth().toLong() * (1 + id % 3))
                assertThat(row[7]).isEqualTo(month.plusMonths(1).atDay(10).toString())
            }
        }
        assertThat(invoiceKeys.size).isEqualTo(36000)
    }

    @Test fun `generation is reproducible and CSV escapes text`() {
        val one = directory.resolve("one")
        val two = directory.resolve("two")
        generate(one, 1)
        generate(two, 1)
        for (table in csvTables) {
            assertThat(Files.readAllBytes(two.resolve("$table.csv"))).isEqualTo(Files.readAllBytes(one.resolve("$table.csv")))
        }
        assertThat(csv("a,b")).isEqualTo("\"a,b\"")
        assertThat(csv("a\"b")).isEqualTo("\"a\"\"b\"")
        assertThat(csv("a\nb")).isEqualTo("\"a\nb\"")
    }

    @Test fun `producer uses shared routing and generates full split and unpaid invoices`() {
        fun invoice(id: Long) =
            obj(
                "realty_id" to number(id),
                "user_id" to number(id),
                "deadline" to text("2023-12-10"),
                "price" to number(900L),
            )

        assertThat((1uL..6uL).map(::shardFor)).containsExactly(1uL, 2uL, 3uL, 1uL, 2uL, 3uL)
        assertThat(paymentsFor(invoice(1)).single().id("price")).isEqualTo(900uL)
        val partial = paymentsFor(invoice(8))
        assertThat(partial.map { it.id("price") }).containsExactly(300uL, 300uL)
        assertThat(partial.map { it.value("created_at") }).containsExactly("2023-12-01 12:00:00", "2023-12-02 12:00:00")
        assertThat(partial.map { it.value("invoice_deadline") }).containsOnly("2023-12-10")
        assertThat(paymentsFor(invoice(10))).isEmpty()
    }
}
