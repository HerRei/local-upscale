const BENCHMARK_MODEL_SPEEDS_KEY = 'localsr.benchmark.model-speeds';
const BENCHMARK_KANDINSKY_KEY = 'localsr.benchmark.kandinsky';
const BENCHMARK_GPU_ONLY_KEY = 'localsr.benchmark.gpu-only';
const BENCHMARK_ADDED_KEY = 'localsr.benchmark.added-models.v1';

export interface BenchmarkRunPrefs {
  modelSpeeds: boolean;
  kandinsky: boolean;
}

export function readBenchmarkGpuOnly(): boolean {
  try {
    return localStorage.getItem(BENCHMARK_GPU_ONLY_KEY) === 'true';
  } catch (error) {
    if (error instanceof DOMException) return false;
    throw error;
  }
}

export function writeBenchmarkGpuOnly(gpuOnly: boolean): void {
  try {
    localStorage.setItem(BENCHMARK_GPU_ONLY_KEY, String(gpuOnly));
  } catch (error) {
    if (error instanceof DOMException) return;
    throw error;
  }
}

export function readBenchmarkRunPrefs(): BenchmarkRunPrefs {
  try {
    return {
      modelSpeeds: localStorage.getItem(BENCHMARK_MODEL_SPEEDS_KEY) !== 'false',
      kandinsky: localStorage.getItem(BENCHMARK_KANDINSKY_KEY) === 'true',
    };
  } catch {
    return { modelSpeeds: true, kandinsky: false };
  }
}

export function writeBenchmarkRunPrefs(prefs: BenchmarkRunPrefs): void {
  try {
    localStorage.setItem(BENCHMARK_MODEL_SPEEDS_KEY, String(prefs.modelSpeeds));
    localStorage.setItem(BENCHMARK_KANDINSKY_KEY, String(prefs.kandinsky));
  } catch {
    /* Defaults still work without storage. */
  }
}

export function readBenchmarkAdded(): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(BENCHMARK_ADDED_KEY) ?? '[]');
    return Array.isArray(value)
      ? [...new Set(value.filter((id): id is string => typeof id === 'string'))]
      : [];
  } catch {
    return [];
  }
}

export function writeBenchmarkAdded(ids: string[]): void {
  try {
    localStorage.setItem(BENCHMARK_ADDED_KEY, JSON.stringify(ids));
  } catch {
    /* Keep in memory. */
  }
}
