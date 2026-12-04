import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  getCampusBrowserBridge,
  parseCampusBrowserEvent,
  readCampusBrowserState,
  type CampusBrowserBridge,
} from './campus-browser';
import { CampusBrowserToggle } from './components/CampusBrowserToggle';

const originalWindow = globalThis.window;

afterEach(() => {
  if (originalWindow === undefined) {
    // @ts-expect-error restore node global
    delete globalThis.window;
  } else {
    globalThis.window = originalWindow;
  }
});

describe('campus browser bridge helpers & toggle', () => {
  it('stays hidden and returns safe defaults when desktop bridge is absent', () => {
    expect(getCampusBrowserBridge()).toBeNull();
    expect(readCampusBrowserState()).toEqual({ open: false, url: '', title: '' });
    expect(renderToStaticMarkup(createElement(CampusBrowserToggle))).toBe('');
  });

  it('renders toggle button with synced open state when desktop bridge is injected', () => {
    const bridge: CampusBrowserBridge = {
      toggle: vi.fn(),
      open: vi.fn(),
      close: vi.fn(),
      getState: () => ({ open: true, url: 'https://jw.scut.edu.cn', title: '教务' }),
    };
    globalThis.window = { __campusBrowser: bridge } as unknown as Window & typeof globalThis;

    expect(readCampusBrowserState()).toEqual({
      open: true,
      url: 'https://jw.scut.edu.cn',
      title: '教务',
    });
    const html = renderToStaticMarkup(createElement(CampusBrowserToggle));
    expect(html).toContain('class="campus-browser-toggle"');
    expect(html).toContain('aria-pressed="true"');
    expect(html).toContain('收起校园浏览器');
    expect(html).toContain('校园浏览器');
  });

  it('parses valid campus-browser-state event payloads and rejects invalid ones', () => {
    expect(parseCampusBrowserEvent(null)).toBeNull();
    expect(parseCampusBrowserEvent('invalid')).toBeNull();
    expect(
      parseCampusBrowserEvent({ open: true, url: 'https://sso.scut.edu.cn', title: 'SSO' })
    ).toEqual({ open: true, url: 'https://sso.scut.edu.cn', title: 'SSO' });
  });
});
