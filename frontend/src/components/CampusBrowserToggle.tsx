import { useEffect, useState } from 'react';
import { PanelRight } from 'lucide-react';
import {
  getCampusBrowserBridge,
  parseCampusBrowserEvent,
  readCampusBrowserState,
  type CampusBrowserState,
} from '../campus-browser';

export function CampusBrowserToggle() {
  const [available, setAvailable] = useState(() => Boolean(getCampusBrowserBridge()));
  const [state, setState] = useState<CampusBrowserState>(() => readCampusBrowserState());

  useEffect(() => {
    const onReady = () => {
      setAvailable(Boolean(getCampusBrowserBridge()));
      setState(readCampusBrowserState());
    };
    const onState = (event: Event) => {
      const parsed = parseCampusBrowserEvent((event as CustomEvent).detail);
      if (parsed) {
        setAvailable(Boolean(getCampusBrowserBridge()));
        setState(parsed);
      }
    };
    window.addEventListener('campus-browser-ready', onReady);
    window.addEventListener('campus-browser-state', onState);
    onReady();
    return () => {
      window.removeEventListener('campus-browser-ready', onReady);
      window.removeEventListener('campus-browser-state', onState);
    };
  }, []);

  if (!available) return null;

  return (
    <button
      type="button"
      className="campus-browser-toggle"
      aria-label={state.open ? '收起校园浏览器' : '校园浏览器'}
      aria-pressed={state.open}
      title={state.open ? '收起校园浏览器 (⌘\\)' : '打开校园浏览器 (⌘\\)'}
      onClick={() => getCampusBrowserBridge()?.toggle()}
    >
      <PanelRight size={15} aria-hidden="true" />
      <span>校园浏览器</span>
    </button>
  );
}
