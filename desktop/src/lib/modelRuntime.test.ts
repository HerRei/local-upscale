import { describe, expect, it } from 'vitest';
import rawCatalog from '../../src-tauri/resources/model-catalog.json';
import { modelRuntimeLabel } from './modelCopy';

describe('modelRuntimeLabel', () => {
  it('names ONNX Runtime for the ONNX models and Spandrel for the PyTorch ones', () => {
    const models = rawCatalog.models as { model_id: string; engine_id: string }[];
    const byId = (id: string) => models.find((model) => model.model_id === id)!;
    expect(modelRuntimeLabel(byId('localsr_diagnosis_v2'))).toBe('ONNX Runtime');
    expect(modelRuntimeLabel(byId('migan'))).toBe('ONNX Runtime');
    expect(modelRuntimeLabel(byId('rawdenoise_treenet'))).toBe('ONNX Runtime');
    expect(modelRuntimeLabel(byId('localsr_quick_x4_v1'))).toBe('Spandrel');
  });
});
