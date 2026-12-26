// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, onTestFinished, vi } from 'vitest';
import EngineManagerDialog from './EngineManagerDialog.svelte';
import { demoSnapshot } from './lib/demo';

afterEach(cleanup);

it('reinstalls an unverified engine when Use is clicked', async () => {
  const engines = demoSnapshot().engines!;
  engines.installed.push({
    id: 'windows-x86_64-directml-old',
    backend: 'directml',
    bundled: false,
    active: false,
    path: '',
    needs_reinstall: true,
  });
  const onDownload = vi.fn();
  const onUse = vi.fn();
  render(EngineManagerDialog, {
    engines,
    onDownload,
    onUse,
    onClose: vi.fn(),
    onRefreshCatalog: vi.fn(),
    onCancelDownload: vi.fn(),
    onRemove: vi.fn(),
    onImport: vi.fn(),
  });
  const row = screen.getByText('DirectML').closest('li')!;
  expect(within(row).getByText(/Needs reinstall/)).toBeTruthy();
  await userEvent.click(within(row).getByRole('button', { name: 'Use' }));
  expect(onDownload).toHaveBeenCalledWith('directml');
  expect(onUse).not.toHaveBeenCalled();
});

it('retries the current removal error after an earlier download error', async () => {
  const engines = demoSnapshot().engines!;
  engines.download = {
    stage: 'error',
    backend: 'cuda',
    engine_id: 'cuda',
    downloaded: 0,
    total: 0,
    error: 'Download failed',
  };
  engines.installed.push({
    id: 'directml',
    backend: 'directml',
    bundled: false,
    active: false,
    path: '',
  });
  const onRemove = vi.fn();
  const onDownload = vi.fn();
  render(EngineManagerDialog, {
    engines,
    errorMessage: 'Removal failed',
    errorBackend: 'directml',
    errorAction: 'remove',
    onRemove,
    onDownload,
    onClose: vi.fn(),
    onRefreshCatalog: vi.fn(),
    onCancelDownload: vi.fn(),
    onUse: vi.fn(),
    onImport: vi.fn(),
  });
  const row = screen.getByText('DirectML').closest('li')!;
  expect(within(row).getByText('Removal failed')).toBeTruthy();
  await userEvent.click(within(row).getByRole('button', { name: 'Try again' }));
  expect(onRemove).toHaveBeenCalledWith('directml');
  expect(onDownload).not.toHaveBeenCalled();
});

it('shows a Verify button next to Remove and triggers onVerify with the engine id', async () => {
  const engines = demoSnapshot().engines!;
  engines.installed.push({
    id: 'windows-x86_64-directml-ok',
    backend: 'directml',
    bundled: false,
    active: false,
    path: '',
  });
  const onVerify = vi.fn();
  const { rerender } = render(EngineManagerDialog, {
    engines,
    onVerify,
    onClose: vi.fn(),
    onRefreshCatalog: vi.fn(),
    onDownload: vi.fn(),
    onCancelDownload: vi.fn(),
    onUse: vi.fn(),
    onRemove: vi.fn(),
    onImport: vi.fn(),
  });
  const row = screen.getByText('DirectML').closest('li')!;
  const verifyButton = within(row).getByRole('button', { name: 'Verify DirectML' });
  expect(verifyButton.className).toContain('link-button');
  await userEvent.click(verifyButton);
  expect(onVerify).toHaveBeenCalledWith('windows-x86_64-directml-ok');

  await rerender({
    engines,
    verifiedBackend: 'directml',
    onVerify,
    onClose: vi.fn(),
    onRefreshCatalog: vi.fn(),
    onDownload: vi.fn(),
    onCancelDownload: vi.fn(),
    onUse: vi.fn(),
    onRemove: vi.fn(),
    onImport: vi.fn(),
  });
  expect(within(row).getByText(/Verified/)).toBeTruthy();
});

it('shows size and time left while an engine downloads without Downloading… or percent', async () => {
  onTestFinished(() => {
    vi.useRealTimers();
  });
  vi.useFakeTimers();

  const total = 2_400_000_000;
  const base = demoSnapshot().engines!;
  const engines = {
    ...base,
    download: {
      stage: 'downloading' as const,
      backend: 'cuda',
      engine_id: 'windows-x86_64-cuda-demo',
      downloaded: 1_170_000_000,
      total,
      error: null,
    },
  };
  const { rerender } = render(EngineManagerDialog, {
    engines,
    onClose: vi.fn(),
    onRefreshCatalog: vi.fn(),
    onDownload: vi.fn(),
    onCancelDownload: vi.fn(),
    onUse: vi.fn(),
    onRemove: vi.fn(),
    onImport: vi.fn(),
  });
  const row = screen.getByText('NVIDIA CUDA').closest('li')!;
  expect(within(row).getByText('1.2 of 2.4 GB')).toBeTruthy();

  for (let sec = 1; sec <= 4; sec += 1) {
    vi.advanceTimersByTime(1000);
    await rerender({
      engines: {
        ...base,
        download: {
          stage: 'downloading',
          backend: 'cuda',
          engine_id: 'windows-x86_64-cuda-demo',
          downloaded: 1_170_000_000 + sec * 6_700_000,
          total,
          error: null,
        },
      },
      onClose: vi.fn(),
      onRefreshCatalog: vi.fn(),
      onDownload: vi.fn(),
      onCancelDownload: vi.fn(),
      onUse: vi.fn(),
      onRemove: vi.fn(),
      onImport: vi.fn(),
    });
  }

  expect(within(row).getByText('1.2 of 2.4 GB · about 3 min left')).toBeTruthy();
  expect(within(row).queryByText(/Downloading…|%/)).toBeNull();
});

it('shows an engine waiting for its file list as waiting, with a check and the offline import', async () => {
  const engines = demoSnapshot().engines!;
  engines.installed.push({
    id: 'windows-x86_64-directml-070',
    backend: 'directml',
    bundled: false,
    active: false,
    path: '',
    needs_reinstall: false,
    awaiting_file_list: true,
  });
  const onDownload = vi.fn();
  const onUse = vi.fn();
  const onVerify = vi.fn();
  const onRefreshCatalog = vi.fn();
  render(EngineManagerDialog, {
    engines,
    onDownload,
    onUse,
    onVerify,
    onRefreshCatalog,
    onClose: vi.fn(),
    onCancelDownload: vi.fn(),
    onRemove: vi.fn(),
    onImport: vi.fn(),
  });
  const row = screen.getByText('DirectML').closest('li')!;
  expect(within(row).getByText(/Waiting for its file list/)).toBeTruthy();
  expect(within(row).queryByText(/Needs reinstall/)).toBeNull();
  expect(within(row).queryByText('Active')).toBeNull();
  expect(
    within(row).getByText(
      /import this version's engine package with its \.engine-files\.json \(Import engine from file…\)/,
    ),
  ).toBeTruthy();
  expect(within(row).queryByRole('button', { name: 'Use' })).toBeNull();
  expect(within(row).queryByRole('button', { name: /Verify/ })).toBeNull();
  await userEvent.click(within(row).getByRole('button', { name: 'Check again' }));
  expect(onRefreshCatalog).toHaveBeenCalled();
  expect(onDownload).not.toHaveBeenCalled();
  expect(onUse).not.toHaveBeenCalled();
});

it('lets a waiting engine that never gets its list be installed again and says why', async () => {
  const engines = demoSnapshot().engines!;
  engines.installed = [
    {
      id: 'windows-x86_64-cuda-070',
      backend: 'cuda',
      bundled: false,
      active: false,
      path: '',
      awaiting_file_list: true,
      selected: true,
      file_list_error: 'Could not download its file list: network error',
    },
  ];
  const onDownload = vi.fn();
  const onRemove = vi.fn();
  render(EngineManagerDialog, {
    engines,
    onDownload,
    onRemove,
    onUse: vi.fn(),
    onRefreshCatalog: vi.fn(),
    onClose: vi.fn(),
    onCancelDownload: vi.fn(),
    onImport: vi.fn(),
  });
  const row = screen.getByText('NVIDIA CUDA').closest('li')!;
  expect(within(row).getByRole('alert').textContent).toBe(
    'Could not download its file list: network error',
  );
  expect(within(row).getByText(/before it starts it\./)).toBeTruthy();
  // The host refuses to remove the engine it was told to use: no Remove to refuse.
  expect(within(row).queryByRole('button', { name: 'Remove' })).toBeNull();
  await userEvent.click(within(row).getByRole('button', { name: 'Download' }));
  expect(onDownload).toHaveBeenCalledWith('cuda');
});

it('says the engine that came with the app runs while one of its kind waits for its list', () => {
  // Windows CPU after an offline update from 0.6: the built-in CPU engine runs meanwhile.
  const engines = demoSnapshot().engines!;
  engines.installed.push({
    id: 'windows-x86_64-cpu-070',
    backend: 'cpu',
    bundled: false,
    active: false,
    path: '',
    awaiting_file_list: true,
    selected: true,
  });
  render(EngineManagerDialog, {
    engines,
    onDownload: vi.fn(),
    onRemove: vi.fn(),
    onUse: vi.fn(),
    onRefreshCatalog: vi.fn(),
    onClose: vi.fn(),
    onCancelDownload: vi.fn(),
    onImport: vi.fn(),
  });
  const row = screen.getByText('CPU').closest('li')!;
  expect(within(row).getByText('Active')).toBeTruthy();
  expect(
    within(row).getByText(/until then it runs the engine that came with the app/),
  ).toBeTruthy();
  expect(within(row).queryByText(/before it starts it/)).toBeNull();
  expect(within(row).queryByRole('button', { name: 'Remove' })).toBeNull();
});

it('offers Remove for a waiting engine the host was not told to use', async () => {
  // An old engine folder of several GB that will never get its list, offline.
  const engines = demoSnapshot().engines!;
  engines.installed.push({
    id: 'windows-x86_64-directml-064',
    backend: 'directml',
    bundled: false,
    active: false,
    path: '',
    awaiting_file_list: true,
  });
  const onRemove = vi.fn();
  render(EngineManagerDialog, {
    engines,
    onRemove,
    onDownload: vi.fn(),
    onUse: vi.fn(),
    onRefreshCatalog: vi.fn(),
    onClose: vi.fn(),
    onCancelDownload: vi.fn(),
    onImport: vi.fn(),
  });
  const row = screen.getByText('DirectML').closest('li')!;
  await userEvent.click(within(row).getByRole('button', { name: 'Remove' }));
  expect(within(row).getByText('Remove DirectML?')).toBeTruthy();
  await userEvent.click(within(row).getByRole('button', { name: 'Remove' }));
  expect(onRemove).toHaveBeenCalledWith('windows-x86_64-directml-064');
});

it('an unreachable download offers Try again and Portable download', async () => {
  const engines = demoSnapshot().engines!;
  const portableUrl = 'https://localsr.com/download/#portable';
  engines.download = {
    stage: 'error',
    backend: 'cuda',
    engine_id: 'windows-x86_64-cuda-demo',
    downloaded: 0,
    total: 0,
    error: JSON.stringify({
      code: 'unreachable',
      hosts: ['localsr.com', 'github.com'],
      portable_url: portableUrl,
    }),
  };
  const onDownload = vi.fn();
  const onOpenPortableDownload = vi.fn(async () => {});
  render(EngineManagerDialog, {
    engines,
    onDownload,
    onOpenPortableDownload,
    onClose: vi.fn(),
    onRefreshCatalog: vi.fn(),
    onCancelDownload: vi.fn(),
    onUse: vi.fn(),
    onRemove: vi.fn(),
    onImport: vi.fn(),
  });
  const row = screen.getByText('NVIDIA CUDA').closest('li')!;
  expect(within(row).getByText('Could not reach localsr.com or github.com.')).toBeTruthy();
  expect(
    within(row).getByText('Check your connection, or a firewall or antivirus that blocks them.'),
  ).toBeTruthy();
  const portable = within(row).getByRole('button', { name: 'Portable download' });
  expect(portable.getAttribute('title')).toBe(
    'Opens the download page for the portable copy, which has its engine inside.',
  );
  await userEvent.click(portable);
  expect(onOpenPortableDownload).toHaveBeenCalledWith(portableUrl);

  await userEvent.click(within(row).getByRole('button', { name: 'Try again' }));
  expect(onDownload).toHaveBeenCalledWith('cuda');

  onOpenPortableDownload.mockRejectedValueOnce({
    code: 'no_handler',
    path_or_url: portableUrl,
  });
  await userEvent.click(portable);
  expect(within(row).getByText('No web browser is set up on this system.')).toBeTruthy();
  expect(within(row).getByRole('button', { name: 'Copy link' })).toBeTruthy();

  await userEvent.click(within(row).getByRole('button', { name: 'Not now' }));
  expect(within(row).queryByText('Could not reach localsr.com or github.com.')).toBeNull();
});

it('asks for inline confirmation before removing an engine, Cancel/Escape abort, and Remove confirms', async () => {
  const engines = demoSnapshot().engines!;
  engines.installed.push({
    id: 'windows-x86_64-directml-ok',
    backend: 'directml',
    bundled: false,
    active: false,
    path: '',
  });
  const onRemove = vi.fn();
  const onClose = vi.fn();
  render(EngineManagerDialog, {
    engines,
    onRemove,
    onClose,
    onRefreshCatalog: vi.fn(),
    onDownload: vi.fn(),
    onCancelDownload: vi.fn(),
    onUse: vi.fn(),
    onImport: vi.fn(),
  });
  const row = screen.getByText('DirectML').closest('li')!;
  await userEvent.click(within(row).getByRole('button', { name: 'Remove' }));

  // Inline confirmation appears, Cancel is focused, and onRemove has not been called yet.
  expect(onRemove).not.toHaveBeenCalled();
  expect(within(row).getByText('Remove DirectML?')).toBeTruthy();
  const cancelBtn = within(row).getByRole('button', { name: 'Cancel' });
  expect(document.activeElement).toBe(cancelBtn);

  // Escape cancels only the inline confirmation, not the dialog.
  await userEvent.keyboard('{Escape}');
  expect(onClose).not.toHaveBeenCalled();
  expect(onRemove).not.toHaveBeenCalled();
  expect(within(row).queryByText('Remove DirectML?')).toBeNull();

  // Opening again and clicking Cancel also aborts.
  await userEvent.click(within(row).getByRole('button', { name: 'Remove' }));
  await userEvent.click(within(row).getByRole('button', { name: 'Cancel' }));
  expect(onRemove).not.toHaveBeenCalled();
  expect(within(row).queryByText('Remove DirectML?')).toBeNull();

  // Opening again and confirming calls onRemove with the engine id.
  await userEvent.click(within(row).getByRole('button', { name: 'Remove' }));
  await userEvent.click(within(row).getByRole('button', { name: 'Remove' }));
  expect(onRemove).toHaveBeenCalledWith('windows-x86_64-directml-ok');
});

it('explains why LocalSR uses the active recommended engine instead of telling the user to switch', () => {
  const cases: [string, string, string, string][] = [
    [
      'directml',
      "Your NVIDIA GeForce GTX 850M is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). Use the DirectML engine on this computer.",
      "Your NVIDIA GeForce GTX 850M is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). LocalSR uses the DirectML engine on this computer.",
      'DirectML',
    ],
    [
      'directml',
      "Your NVIDIA driver (550.54) is older than 580, which LocalSR's CUDA engine needs for your NVIDIA GeForce RTX 3060. Update your NVIDIA driver, or use the DirectML engine on this computer.",
      "Your NVIDIA driver (550.54) is older than 580, which LocalSR's CUDA engine needs for your NVIDIA GeForce RTX 3060. LocalSR uses the DirectML engine on this computer; update your NVIDIA driver to use CUDA.",
      'DirectML',
    ],
    [
      'rocm',
      "Your NVIDIA GeForce GTX 850M is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). Use the ROCm engine on this computer.",
      "Your NVIDIA GeForce GTX 850M is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). LocalSR uses the ROCm engine on this computer.",
      'AMD ROCm',
    ],
    [
      'cpu',
      "Your NVIDIA GeForce GTX 850M is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). Use the CPU engine (slower than a graphics card) on this computer.",
      "Your NVIDIA GeForce GTX 850M is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). LocalSR uses the CPU engine (slower than a graphics card) on this computer.",
      'CPU',
    ],
    [
      'cpu',
      'Your NVIDIA GeForce 8800 GT cannot run DirectML (it needs Direct3D 12). Use the CPU engine (slower than a graphics card) on this computer.',
      'Your NVIDIA GeForce 8800 GT cannot run DirectML (it needs Direct3D 12). LocalSR uses the CPU engine (slower than a graphics card) on this computer.',
      'CPU',
    ],
  ];

  for (const [backend, reason, expected, label] of cases) {
    cleanup();
    const engines = demoSnapshot().engines!;
    engines.active_backend = backend;
    engines.installed = [
      {
        id: `engine-${backend}`,
        backend,
        bundled: true,
        active: true,
        path: '',
      },
    ];
    engines.recommendation = { backend, cuda_unavailable_reason: reason };
    render(EngineManagerDialog, {
      engines,
      onClose: vi.fn(),
      onRefreshCatalog: vi.fn(),
      onDownload: vi.fn(),
      onCancelDownload: vi.fn(),
      onUse: vi.fn(),
      onRemove: vi.fn(),
      onImport: vi.fn(),
    });
    expect(screen.getByText(expected)).toBeTruthy();
    expect(screen.queryByText(/Use the .* on this computer\./)).toBeNull();
    const row = screen.getByText(label).closest('li')!;
    expect(within(row).getByText('Active')).toBeTruthy();
  }
});

it('keeps the switch suggestion in the Engine dialog when the recommended engine is not active yet', () => {
  const engines = demoSnapshot().engines!;
  const reason =
    "Your NVIDIA GeForce GTX 850M is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). Use the DirectML engine on this computer.";
  engines.active_backend = 'cpu';
  engines.recommendation = { backend: 'directml', cuda_unavailable_reason: reason };
  render(EngineManagerDialog, {
    engines,
    onClose: vi.fn(),
    onRefreshCatalog: vi.fn(),
    onDownload: vi.fn(),
    onCancelDownload: vi.fn(),
    onUse: vi.fn(),
    onRemove: vi.fn(),
    onImport: vi.fn(),
  });
  expect(screen.getByText(reason)).toBeTruthy();
});
