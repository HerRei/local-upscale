# Contributing

LocalSR restores images and video on the user's own computer. Changes should keep
processing observable, cancellation reliable and source files untouched.

## Building from source

You need Python 3.11, Node.js, a stable Rust toolchain and
[Tauri's platform prerequisites](https://v2.tauri.app/start/prerequisites/). From the repository root:

```sh
./local-ci.sh setup
cd desktop && npm run tauri -- dev
```

`setup` installs the development dependencies, and the second line starts the app. `./local-ci.sh`
on its own runs every check that works on a development machine, and
[Development](docs/development.md) lists the single steps. Model downloads, GPU runs and checks of an
installed package are separate, see [Testing](docs/testing.md).

The interface is Svelte in Tauri ([`desktop/`](desktop/README.md)), with a Rust host for the queue,
settings and updates, and a separate Python worker in [`src/localsr/`](src/localsr) that runs PyTorch
and Spandrel. The [worker protocol](protocol/README.md), the [command line](docs/automation.md) and
[releasing](docs/releasing.md) are documented on their own. The iPhone and Android app is a separate
Swift project built with Skip, in [`mobile/`](mobile/README.md).

## Making a change

Keep a change small enough to review. In the pull request, describe the problem,
the resulting behaviour and the checks you ran. Add a regression test for a
reproducible bug. For visual changes, attach a screenshot.

Run the desktop app for interface changes, and test the installed package when
you touch native integration, worker startup or bundled dependencies. Say which
operating system, GPU and driver you used. A CPU smoke test says nothing about
GPU support.

## Boundaries to keep

- PyTorch and Spandrel stay in the inference worker. A worker failure must not
  take down the app.
- Worker stdout is JSON Lines, and diagnostics go to stderr.
- Native operations go through Rust, with access limited to the files the user
  chose.
- Output files never replace an existing file and are never copied into their
  final name (hard link, else a no-replace rename, else a placeholder that is
  renamed over, see `output_publish.py`).
- Temporary files are cleaned up, and jobs can be cancelled at any point.
- Model files are verified by size and SHA-256 before deserialization.
- Model downloads stay optional, and each author's terms and attribution stay
  visible.

Write comments that explain a constraint or a non-obvious choice. Remove code
when its replacement is verified rather than leaving both. Vendored third-party
code keeps its provenance and formatting.

Do not commit checkpoints, media, runtime profiles, signing material, virtual
environments or local test artifacts. The one exception are the two small models
the mobile app bundles in `mobile/Models/`, because it can't build without them.

## Licence

The desktop app is under the GNU AGPL v3 only, with the section 7 terms in
[`LICENSE-EXCEPTIONS`](LICENSE-EXCEPTIONS). `mobile/` and `integrations/` are under the
MIT licence. Before your first pull request can be merged, agree to the
[contributor licence agreement](docs/legal/CLA.md). It lets the maintainer relicense
contributions, for example to keep the section 7 terms or to change the licence later,
and you keep your copyright.

## Reports and proposals

Use [GitHub Issues](https://github.com/HerRei/local-upscale/issues) for bugs and
feature requests, and [SECURITY.md](SECURITY.md) for vulnerabilities. For a
proposal, explain the use case and its effect on processing time, memory, output
quality and platform support.
