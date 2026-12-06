import type { MediaItem } from './types';

export interface NeedThumbnailParams {
  media: MediaItem;
  active: boolean;
  request?: (media: MediaItem) => void;
}

export function needThumbnail(node: HTMLElement, initial: NeedThumbnailParams) {
  let params = initial;
  let observer: IntersectionObserver | null = null;

  function disconnect(): void {
    observer?.disconnect();
    observer = null;
  }

  function shouldRequest(): boolean {
    return (
      params.active &&
      Boolean(params.request) &&
      params.media.probe_status === 'ready' &&
      !params.media.preview_data_url
    );
  }

  function sync(): void {
    disconnect();
    if (!shouldRequest()) return;
    if (typeof IntersectionObserver === 'undefined') {
      params.request?.(params.media);
      return;
    }
    observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          disconnect();
          if (shouldRequest()) params.request?.(params.media);
        }
      },
      { rootMargin: '200px' },
    );
    observer.observe(node);
  }

  sync();

  return {
    update(next: NeedThumbnailParams) {
      params = next;
      sync();
    },
    destroy() {
      disconnect();
    },
  };
}
