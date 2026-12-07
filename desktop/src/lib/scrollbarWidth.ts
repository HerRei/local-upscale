/**
 * Windows and Linux draw scrollbars beside the content (about 15 px); macOS lays them over it.
 * The Enhance column keeps a gutter for its scrollbar, so without this its content would be
 * 15 px narrower there than on a Mac, and names and segments cut at 125 %. The width is
 * published as `--scrollbar-width` and added to the column.
 */
export function measureScrollbarWidth(doc: Document = document): number {
  const probe = doc.createElement('div');
  probe.style.cssText =
    // The same gutter the column keeps (Chromium reserves it even where a test browser hides
    // scrollbars) over content that overflows (WebKit only makes room then), so this measures
    // exactly what the column loses in either engine.
    'position:absolute;top:-9999px;left:-9999px;width:100px;height:50px;overflow-y:auto;scrollbar-gutter:stable;visibility:hidden';
  const content = doc.createElement('div');
  content.style.height = '100px';
  probe.append(content);
  doc.body.append(probe);
  const width = Math.max(0, probe.offsetWidth - probe.clientWidth);
  probe.remove();
  return width;
}

/** Measures now and again once the page has loaded (late style sheets); returns a cleanup. */
export function trackScrollbarWidth(win: Window = window): () => void {
  const doc = win.document;
  const apply = () =>
    doc.documentElement.style.setProperty('--scrollbar-width', `${measureScrollbarWidth(doc)}px`);
  apply();
  win.addEventListener('load', apply);
  return () => win.removeEventListener('load', apply);
}
