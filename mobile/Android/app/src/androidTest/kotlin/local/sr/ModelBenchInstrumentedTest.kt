package local.sr

import android.app.ActivityManager
import android.content.Context
import android.graphics.BitmapFactory
import android.os.Build
import android.os.Bundle
import android.os.Debug
import android.util.Log
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.google.ai.edge.litert.Accelerator
import com.google.ai.edge.litert.BuiltinNpuAcceleratorProvider
import com.google.ai.edge.litert.CompiledModel
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assume.assumeTrue
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import kotlin.math.log10

/**
 * LiteRT benchmark of the model candidates (XS, S, M) next to Best and Fast on a real Android phone.
 *
 * The models are assets of the TEST apk only (Models/android-candidates and Models/android, staged by the
 * stageLocalsrBenchAssets Gradle task), never of the shipping app. The test skips itself unless the
 * instrumentation argument `bench` is `1`, so the regular connected tests do not run it on the emulator.
 *
 * Per model it runs these cells and writes one JSON document (logcat tag LocalSRBench, an INSTRUMENTATION_STATUS
 * line, and files/localsr-model-bench-<device>.json in the app's external files dir):
 *  - CPU: XNNPACK, all cores up to 8.
 *  - GPU_ONLY: Options(GPU). If this compiles, the whole graph runs on the GPU; if some op is not supported
 *    the compile fails (the app relies on that: it never lets the GPU path fall back silently). The error text
 *    names the cause, e.g. a GATHER_ND in the replicate pad or the pixel shuffle's reshape/transpose chain.
 *  - GPU_WITH_CPU_FALLBACK: Options(GPU, CPU). Unsupported ops run on the CPU; compare its ms/tile with
 *    GPU_ONLY (or with CPU when GPU_ONLY failed) to see how much a fallback costs.
 *  - NPU: only when the vendor runtime is already on the device (nothing is downloaded).
 * The CompiledModel API does not expose delegate partition counts, so the compile-time logcat lines that
 * mention partitions, delegates, nodes or fallbacks are captured per cell (`delegateLog`) as the closest
 * evidence of where the graph was split.
 */
@RunWith(AndroidJUnit4::class)
class ModelBenchInstrumentedTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val appContext: Context = instrumentation.targetContext
    private val testAssets = instrumentation.context.assets

    private val side = 384
    private val outSide = 1536
    private val tileMegapixels = side.toDouble() * side / 1_000_000

    @Test
    fun benchmarkLiteRtModels() {
        val args = InstrumentationRegistry.getArguments()
        assumeTrue("run with -e bench 1 (see docs/model-candidates-2026-11.md)", args.getString("bench") == "1")
        val runs = args.getString("runs")?.toIntOrNull()?.coerceAtLeast(1) ?: 30
        val warmup = args.getString("warmup")?.toIntOrNull()?.coerceAtLeast(0) ?: 5

        val available = testAssets.list("")?.toSet() ?: emptySet()
        val models = listOf("xs", "s", "m", "anime", "best", "fast").filter { "localsr_$it.tflite" in available }
        assertTrue("shipped models missing from the test APK",
            listOf("xs", "s", "m", "anime").all { it in models })

        val input = loadTile()
        val results = JSONArray()
        for (name in models) {
            val asset = "localsr_$name.tflite"
            val cpuCell = runCell(name, asset, "CPU", Accelerators(Accelerator.CPU), cpu = true, input, runs, warmup, null)
            results.put(cpuCell.json)
            val cpuOutput = cpuCell.firstOutput
            results.put(runCell(name, asset, "GPU_ONLY", Accelerators(Accelerator.GPU), cpu = false, input, runs, warmup, cpuOutput).json)
            results.put(runCell(name, asset, "GPU_WITH_CPU_FALLBACK", Accelerators(Accelerator.GPU, Accelerator.CPU), cpu = false, input, runs, warmup, cpuOutput).json)
            if (npuReady()) {
                results.put(runCell(name, asset, "NPU", Accelerators(Accelerator.NPU), cpu = false, input, runs, warmup, cpuOutput).json)
            }
        }

        val report = JSONObject()
            .put("schema", 1)
            .put("device", deviceInfo())
            .put("tileMegapixels", tileMegapixels)
            .put("runsPerCell", runs)
            .put("warmup", warmup)
            .put("results", results)
        val text = report.toString(2)
        Log.i(TAG, "LOCALSR_BENCH_JSON " + report.toString())
        val file = File(appContext.getExternalFilesDir(null) ?: appContext.filesDir, "localsr-model-bench-${Build.MODEL.replace(' ', '_')}.json")
        file.writeText(text)
        instrumentation.sendStatus(0, Bundle().apply {
            putString("localsr_bench_file", file.absolutePath)
            putString("localsr_bench_json", report.toString())
        })
    }

    private class Accelerators(vararg val list: Accelerator)

    private class Cell(val json: JSONObject, val firstOutput: FloatArray?)

    private fun runCell(model: String, asset: String, label: String, accelerators: Accelerators, cpu: Boolean, input: FloatArray,
                        runs: Int, warmup: Int, cpuReference: FloatArray?): Cell {
        val cell = JSONObject().put("model", model).put("cell", label)
        val logBefore = readLog().toHashSet()
        val pssBefore = pssKb()
        var compiled: CompiledModel? = null
        try {
            val options = CompiledModel.Options(*accelerators.list)
            if (cpu) options.cpuOptions = CompiledModel.CpuOptions(numThreads = Runtime.getRuntime().availableProcessors().coerceIn(1, 8))
            val t0 = System.nanoTime()
            compiled = CompiledModel.create(testAssets, asset, options)
            val inputs = compiled.createInputBuffers()
            val outputs = compiled.createOutputBuffers()
            cell.put("compileMs", (System.nanoTime() - t0) / 1e6)
            cell.put("pssAfterCompileKb", pssKb()).put("pssBeforeKb", pssBefore)
            cell.put("delegateLog", JSONArray(delegateLines(logBefore)))
            inputs[0].writeFloat(input)
            repeat(warmup) { compiled.run(inputs, outputs) }
            val times = ArrayList<Double>()
            repeat(runs) {
                val t = System.nanoTime()
                compiled.run(inputs, outputs)
                times.add((System.nanoTime() - t) / 1e6)
            }
            cell.put("pssAfterRunKb", pssKb())
            times.sort()
            val median = if (times.size % 2 == 1) times[times.size / 2] else (times[times.size / 2 - 1] + times[times.size / 2]) / 2
            cell.put("ok", true).put("runs", runs)
                .put("tileMsMedian", median).put("tileMsMin", times.first()).put("tileMsMax", times.last())
                .put("tileMsP90", times[minOf(times.size - 1, Math.ceil(times.size * 0.9).toInt() - 1)])
                .put("msPerMegapixel", median / tileMegapixels)
            val output = outputs[0].readFloat()
            check(output.size == outSide * outSide * 3) { "unexpected output size ${output.size}" }
            if (cpuReference != null) cell.put("psnrVsCpu", psnr(output, cpuReference))
            cell.put("outputFinite", output.all { it.isFinite() })
            inputs.forEach { runCatching { it.close() } }
            outputs.forEach { runCatching { it.close() } }
            Log.i(TAG, "$model $label median=${"%.1f".format(median)} ms/tile")
            return Cell(cell, if (cpu) output else null)
        } catch (t: Throwable) {
            cell.put("ok", false).put("error", "${t.javaClass.simpleName}: ${t.message}")
            cell.put("delegateLog", JSONArray(delegateLines(logBefore)))
            Log.w(TAG, "$model $label failed: $t")
            return Cell(cell, null)
        } finally {
            runCatching { compiled?.close() }
        }
    }

    private fun npuReady(): Boolean = runCatching {
        val provider = BuiltinNpuAcceleratorProvider(appContext)
        provider.isDeviceSupported() && provider.isLibraryReady()
    }.getOrDefault(false)

    /** NHWC float32 in [0, 1] from the PNG tile in the test APK assets. */
    private fun loadTile(): FloatArray {
        val bitmap = testAssets.open("bench_tile.png").use { BitmapFactory.decodeStream(it) }
        assertTrue("tile must be ${side}x$side", bitmap.width == side && bitmap.height == side)
        val pixels = IntArray(side * side)
        bitmap.getPixels(pixels, 0, side, 0, 0, side, side)
        val out = FloatArray(side * side * 3)
        for (i in pixels.indices) {
            val p = pixels[i]
            out[i * 3] = ((p shr 16) and 0xFF) / 255f
            out[i * 3 + 1] = ((p shr 8) and 0xFF) / 255f
            out[i * 3 + 2] = (p and 0xFF) / 255f
        }
        return out
    }

    private fun psnr(a: FloatArray, b: FloatArray): Double {
        var sum = 0.0
        for (i in a.indices) { val d = (a[i] - b[i]).toDouble(); sum += d * d }
        val mse = sum / a.size
        return if (mse.isNaN()) -1.0 else if (mse == 0.0) 200.0 else 10 * log10(1 / mse)
    }

    private fun pssKb(): Int = Debug.MemoryInfo().also { Debug.getMemoryInfo(it) }.totalPss

    private fun deviceInfo(): JSONObject {
        val memory = ActivityManager.MemoryInfo().also { (appContext.getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager).getMemoryInfo(it) }
        return JSONObject()
            .put("manufacturer", Build.MANUFACTURER).put("model", Build.MODEL).put("device", Build.DEVICE)
            .put("hardware", Build.HARDWARE).put("sdkInt", Build.VERSION.SDK_INT).put("release", Build.VERSION.RELEASE)
            .put("socManufacturer", if (Build.VERSION.SDK_INT >= 31) Build.SOC_MANUFACTURER else "")
            .put("socModel", if (Build.VERSION.SDK_INT >= 31) Build.SOC_MODEL else "")
            .put("abis", JSONArray(Build.SUPPORTED_ABIS.toList()))
            .put("cores", Runtime.getRuntime().availableProcessors())
            .put("totalMemMb", memory.totalMem / 1_048_576)
    }

    /** The app's own recent logcat lines (an app can read its own process log without READ_LOGS). */
    private fun readLog(): List<String> = runCatching {
        val process = Runtime.getRuntime().exec(arrayOf("logcat", "-d", "-t", "2000", "-v", "brief"))
        val lines = process.inputStream.bufferedReader().readLines()
        process.waitFor()
        lines
    }.getOrDefault(emptyList())

    private fun delegateLines(before: Set<String>): List<String> {
        val pattern = Regex("partition|delegate|node|fall ?back|unsupported|not supported|GATHER|OpenCL|OpenGL|ml_?drift|GPU", RegexOption.IGNORE_CASE)
        return readLog().filter { it !in before && pattern.containsMatchIn(it) && !it.contains(TAG) }.takeLast(40)
    }

    private companion object {
        const val TAG = "LocalSRBench"
    }
}
