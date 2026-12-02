# Integrations

Plugins that connect LocalSR to other programs. They are separate from the desktop app: the app
has no code of theirs, only a request file format and a progress file
(`integrations/contract`).

| Folder | What | Language |
| --- | --- | --- |
| [`lightroom/LocalSR.lrplugin`](lightroom/README.md) | Lightroom Classic plugin | Lua 5.1 |
| [`photoshop`](photoshop/README.md) | Photoshop UXP panel (manifest v5) | JavaScript |
| [`contract`](contract) | Example request and progress files, read by the host's tests and by both plugins' tests | JSON |

Design and decisions: [docs/design/adobe-plugins.md](../docs/design/adobe-plugins.md).
User guide: [docs/adobe-plugins.md](../docs/adobe-plugins.md).

## Tests

```sh
./integrations/check.sh        # LuaJIT and Node; no Adobe app, no network
cargo test --lib launch:: run_report::   # in desktop/src-tauri, the host's side
```

Everything in the plugins that does not need Adobe's apps is behind stubs: the Lua sequence runs
against a stubbed Lightroom and LocalSR, the JavaScript one against a stubbed Photoshop and
UXP. The checks the stubs cannot make are listed in each plugin's README.

## Licence

The files in this folder are MIT-licensed (`LICENSE` here), independently of the licence of the
rest of the repository. They contain no Adobe SDK files and must not: the Lightroom Classic SDK
download (headers, samples, documentation) stays out of the repository. See the "Adobe terms"
section of the design document.
