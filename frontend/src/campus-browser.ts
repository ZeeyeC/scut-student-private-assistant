export type CampusBrowserState = {
  open: boolean;
  url: string;
  title: string;
};

export interface CampusBrowserBridge {
  toggle: () => void;
  open: (url?: string) => void;
  close: () => void;
  getState: () => CampusBrowserState;
}

declare global {
  interface Window {
    __campusBrowser?: CampusBrowserBridge;
  }
}

export function getCampusBrowserBridge(): CampusBrowserBridge | null {
  if (typeof window === 'undefined') return null;
  return window.__campusBrowser ?? null;
}

export function readCampusBrowserState(): CampusBrowserState {
  const bridge = getCampusBrowserBridge();
  if (!bridge) return { open: false, url: '', title: '' };
  try {
    const value = bridge.getState();
    return {
      open: Boolean(value?.open),
      url: typeof value?.url === 'string' ? value.url : '',
      title: typeof value?.title === 'string' ? value.title : '',
    };
  } catch {
    return { open: false, url: '', title: '' };
  }
}

export function parseCampusBrowserEvent(detail: unknown): CampusBrowserState | null {
  if (!detail || typeof detail !== 'object') return null;
  const record = detail as Record<string, unknown>;
  return {
    open: Boolean(record.open),
    url: typeof record.url === 'string' ? record.url : '',
    title: typeof record.title === 'string' ? record.title : '',
  };
}
