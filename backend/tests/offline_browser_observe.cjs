const fs = require('node:fs');
const path = require('node:path');
const Module = require('node:module');

const script = path.basename(process.argv[1] || '');
const out = process.env.DIAG_BROWSER_DIR;
const observe = out && ['gap-preview-mutation-driver.cjs', 'bound-preview-parity-driver.cjs'].includes(script);
const local = raw => {
  const url = new URL(raw);
  return ['http:', 'https:'].includes(url.protocol) && ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
};
const log = (event, fields) => {
  if (observe) fs.appendFileSync(path.join(out, `${script}.ndjson`), `${JSON.stringify({event, ...fields})}\n`);
};

const fetch = globalThis.fetch;
if (fetch) globalThis.fetch = (input, init) => {
  const raw = input instanceof Request ? input.url : input;
  if (!local(raw)) return Promise.reject(new Error('offline fetch requires loopback'));
  return fetch(input, {...init, redirect: 'error'});
};

const load = Module._load;
const wrapped = new WeakSet();
Module._load = function (name, ...args) {
  const value = load.call(this, name, ...args);
  if (name !== 'playwright' || !value.chromium || wrapped.has(value.chromium)) return value;
  wrapped.add(value.chromium);
  const launch = value.chromium.launch.bind(value.chromium);
  value.chromium.launch = async (opts = {}) => {
    const browser = await launch({...opts, proxy: {
      server: 'http://127.0.0.1:1', bypass: 'localhost,127.0.0.1,[::1]',
    }});
    const capture = async pages => {
      const [page] = pages;
      if (observe && page && !page.isClosed()) {
        await page.screenshot({path: path.join(out, `${script}.png`), timeout: 2500}).catch(() => {});
      }
    };
    const create = browser.newContext.bind(browser);
    browser.newContext = async (options = {}) => {
      const context = await create({...options, serviceWorkers: 'block'});
      await context.route('**/*', route => local(route.request().url()) ? route.continue() : route.abort('accessdenied'));
      if (observe) {
        context.on('response', response => {
          const url = new URL(response.url()).pathname;
          if (url.startsWith('/api/')) log('chrome.response', {url, status: response.status()});
        });
        const close = context.close.bind(context);
        context.close = async (...args) => {
          await capture(context.pages());
          return close(...args);
        };
      }
      return context;
    };
    browser.newPage = async options => (await browser.newContext(options)).newPage();
    if (observe) {
      const close = browser.close.bind(browser);
      browser.close = async (...args) => {
        await capture(browser.contexts().flatMap(context => context.pages()));
        return close(...args);
      };
    }
    return browser;
  };
  return value;
};
