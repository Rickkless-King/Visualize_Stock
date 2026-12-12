/* 公开站联系入口：引导访客通过 X 联系作者。
 *
 * 为什么独立成文件而不是改 index.html：被验收过的 index.html 保持字节不变，
 * 由 locale.render_index 无条件注入本脚本，中文/英文两种语言都能看到。
 */
(() => {
  'use strict';

  const X_URL = 'https://x.com/Won58360661Wong';
  const isEn = window.__SITE_LANG__ === 'en';
  const label = isEn ? 'Contact the author on X' : '通过 X 联系作者';
  const title = isEn
    ? 'Questions, feedback or collaboration? Reach me on X.'
    : '有问题、建议或合作？在 X 上联系我。';

  // X 的简约字形（纯 SVG，不依赖外部图标库）
  const xIcon = '<svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor" aria-hidden="true">'
    + '<path d="M18.9 2H22l-6.8 7.8L23 22h-6.3l-4.9-6.4L6.2 22H3.1l7.3-8.4L2.8 2h6.4l4.5 5.9L18.9 2Zm-1.1 18h1.7L7.3 3.9H5.5L17.8 20Z"/></svg>';

  function makeLink(className) {
    const a = document.createElement('a');
    a.className = className;
    a.href = X_URL;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.title = title;
    a.setAttribute('aria-label', label);
    a.innerHTML = xIcon + '<span>' + (isEn ? 'X' : 'X') + '</span>';
    return a;
  }

  function injectTopBar() {
    const bar = document.querySelector('.tabbar-right');
    if (!bar || bar.querySelector('[data-contact-x]')) return;
    const link = makeLink('btn btn-sm');
    link.dataset.contactX = '1';
    link.style.textDecoration = 'none';
    // 放在最右：已知按钮之后，不挤压任何既有控件。
    bar.appendChild(link);
  }

  function injectLanding() {
    const landing = document.getElementById('newTabLanding');
    if (!landing || landing.querySelector('[data-contact-x]')) return;
    const row = document.createElement('div');
    row.className = 'landing-quick-row';
    row.style.marginTop = '-4px';
    row.dataset.contactX = '1';
    const link = makeLink('quick-chip');
    link.dataset.contactX = '1';
    link.style.textDecoration = 'none';
    link.querySelector('span').textContent = label;
    row.appendChild(link);
    landing.appendChild(row);
  }

  function inject() {
    injectTopBar();
    injectLanding();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', inject, { once: true });
  } else {
    inject();
  }

  window.__CONTACT_X_READY__ = true;
})();
