// Translates visible website text into the selected language. English is the source language.
(async function () {
  const picker = document.getElementById('uiLanguage');
  if (!picker || picker.value === 'English') return;
  const language = picker.value;
  const storageKey = 'health-connect-translations-' + language;
  let cache = {};
  try { cache = JSON.parse(localStorage.getItem(storageKey) || '{}'); } catch (_) {}

  const ignored = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'OPTION', 'TEXTAREA']);
  const nodes = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      const parent = node.parentElement;
      if (!parent || ignored.has(parent.tagName) || parent.closest('.language-switch, script, style')) return NodeFilter.FILTER_REJECT;
      const value = node.nodeValue.trim();
      if (!value || !/[A-Za-z]/.test(value)) return NodeFilter.FILTER_REJECT;
      return NodeFilter.FILTER_ACCEPT;
    }
  });
  while (walker.nextNode()) nodes.push(walker.currentNode);

  const originals = nodes.map(n => n.nodeValue);
  const missing = [...new Set(originals.filter(t => !cache[t]))];
  for (let i = 0; i < missing.length; i += 40) {
    try {
      const response = await fetch('/api/translate-ui', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({language, texts: missing.slice(i, i + 40)})
      });
      if (!response.ok) throw new Error('Translation request failed');
      const result = await response.json();
      missing.slice(i, i + 40).forEach((original, j) => {
        cache[original] = result.translations[j] || original;
      });
    } catch (error) {
      console.warn('Health Connect translation unavailable:', error);
      return; // Leave the original English text visible if translation service is unavailable.
    }
  }
  nodes.forEach((node, i) => {
    const original = originals[i];
    const leading = original.match(/^\s*/)[0];
    const trailing = original.match(/\s*$/)[0];
    node.nodeValue = leading + (cache[original] || original).trim() + trailing;
  });
  try { localStorage.setItem(storageKey, JSON.stringify(cache)); } catch (_) {}
})();
