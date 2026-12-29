// Liv — side agent everywhere. Click Talk to Liv and ask a question.
// Liv is intelligent about the whole system: money, route, cliffs, floors,
// picks, land, grants, books, and the foundation. She never invents a
// number, she never prints private numbers into a public page, and when
// she is stuck she hands you to Nic, the real human, by call or text.
(function () {
  'use strict';
  if (window.__livTalk) return;
  window.__livTalk = true;

  var NIC = '561-523-8403';
  var inFreedom = /freedom-gps/.test(window.location.pathname);
  var homeHref = inFreedom ? '../index.html' : 'index.html';
  var freedomHref = inFreedom ? 'private.html' : 'freedom-gps/private.html';

  function tile(field) {
    var el = document.querySelector('[data-field="' + field + '"]');
    var t = el ? el.textContent.trim() : '';
    return (t && t !== '—') ? t : null;
  }
  function pageText(id) {
    var el = document.getElementById(id);
    var t = el ? el.textContent.trim() : '';
    return (t && !/loading/i.test(t)) ? t : null;
  }
  function signedInBits() {
    var bits = [];
    if (tile('net_worth')) bits.push('net worth ' + tile('net_worth'));
    if (tile('total_debt')) bits.push('debt in the route ' + tile('total_debt'));
    if (tile('debt_free_date')) bits.push('debt-free date ' + tile('debt_free_date'));
    if (tile('next_move')) bits.push('next move ' + tile('next_move'));
    if (tile('interest_saved')) bits.push('interest saved ' + tile('interest_saved'));
    return bits;
  }

  var TOPICS = [
    [/next move|what.*do|today|now\b/, function () {
      var nm = tile('next_move');
      return (nm ? 'Your one next move is ' + nm + '. ' : 'Your one next move is to review the next payment due and the next rate cliff before moving any money. ')
        + 'We take one move at a time, we check your floor after the move, and the date updates when more accurate information comes in.';
    }],
    [/money|net worth|balance|account|debt|owe|route|payoff|debt.free/, function () {
      var bits = signedInBits();
      if (bits.length) return 'Here is where you stand from your signed-in record: ' + bits.join(', ') + '. Your payoff date is based on the numbers you gave us today, and as we add more accurate information together, I will update your date and show you exactly what changed.';
      return 'Your money lives privately in Freedom GP$ behind your login, account by account and line by line, and I never invent a number. Sign in to your private Freedom page and I will walk you through your working numbers, your route, and your one next move.';
    }],
    [/cliff|promo|0%|rate|apr|interest|expire|ends/, function () {
      return 'Rate cliffs are watched in your Freedom GP$ route, because a 0% promo that ends quietly can cost real dollars. We pay the cliff debts down as well as we can, we decide two months before each promo ends, and the choices then are a new 0% transfer, emergency headroom after understanding, or finishing monthly.';
    }],
    [/floor|protect|emergency|safe|savings/, function () {
      return 'Protect your floors first, because floors are guardrails and never trading capital. After the floors are safe, we look at the next payment or rate cliff, and then we choose one next move in bottom-line dollars.';
    }],
    [/pick|trade|trading|stock|crypto|bitcoin|btc|market|buy|sell|coinbase|etf|bond|fund/, function () {
      var now = pageText('now-decision'), status = pageText('hero-status');
      var lead = now ? 'OmniSight says this right now: ' + now + ' ' : (status ? 'OmniSight status right now is: ' + status + ' ' : '');
      return lead + 'OmniSight reads every financial pick across crypto, stocks, ETFs, bonds, and funds against one gate and one ledger, and every pick and every pass gets graded against simply holding. Paper first, floors protected, and a live trade happens only when Nic says live trade in his exact direction.';
    }],
    [/land|lot|acre|property|real estate|rental|house/, function () {
      return 'Land is an OmniSight wealth door, and we watch parcels under $50,000 with a pass, watch, or reject grade on cash to clear, exit, flood, wetlands, access, septic or well, and title. Only a clean pass comes to Nic, and there are no bids without his exact approval.';
    }],
    [/grant|contract|government|city|marketing/, function () {
      return 'Grants and contracts are OmniSight wealth doors, and the rule is simple: no spend before written approval. We chase only what Nic qualifies for, we keep the paperwork clean, and every door is ranked in bottom-line dollars against the other doors.';
    }],
    [/book|blood|long road|story|assington|author/, function () {
      return 'The books are The Blood of Assington and The Long Road, four livers and one life, still breathing. Blood opens with a letter to Michael, then the introduction, and the story sells itself because Nic lived it.';
    }],
    [/foundation|liver|larry|transplant|donat|charity|nonprofit/, function () {
      return 'The Long Liver Foundation is helping people help people, with Larry the Liver as its face and transplant families, caregivers, mentorship, and youth at its heart. The foundation is filed in Florida, the IRS determination is pending, and donations stay closed until the determination letter and Florida approval are in hand.';
    }],
    [/freedom|gps|sign in|login|private|client/, function () {
      return 'Freedom GP$ is your private dashboard, the same full system every client gets behind their own login, with me as your side agent giving a daily statement and one next move. Your numbers are yours only, and nobody else sees them.';
    }],
    [/omnisight|wealth|door|opportunit/, function () {
      return 'OmniSight is the extra wealth layer: it sees what is happening across picks, land, grants, contracts, cash yields, real estate, business, and every other door, then Freedom GP$ answers what you should do next. Understand first, then decide.';
    }],
    [/price|cost|pay|charge|free|trial/, function () {
      return 'We get people out of debt, we do not put them deeper into it, and the plan starts free while we set everything up together. Nic walks through the exact terms with you personally before anything is ever charged, with nothing hidden and no small print.';
    }],
    [/who are you|liv|agent|human|nic/, function () {
      return 'I am Liv, your side agent, and I walk you through the system every day in plain complete sentences. Nic is the real human who promotes, sells, and consults, and when I get stuck I hand you straight to him.';
    }],
    [/help|stuck|confus|lost/, function () {
      return 'I am right here, and we will take it one step at a time: where you stand, what to protect, and one next move. If I cannot answer it cleanly, call or text Nic at ' + NIC + ' and a real human takes it from there.';
    }]
  ];

  function answer(q) {
    var s = String(q || '').toLowerCase();
    for (var i = 0; i < TOPICS.length; i++) {
      if (TOPICS[i][0].test(s)) return TOPICS[i][1]();
    }
    return 'Good question, and I will not guess at it. I can walk you through your money, your route, your cliffs and floors, OmniSight picks, land, grants, the books, or the foundation, and for anything else call or text Nic at ' + NIC + ' and a real human takes it from there.';
  }

  var css = document.createElement('style');
  css.textContent =
    '#liv-fab{position:fixed;right:18px;bottom:18px;z-index:9999;background:#c9a227;color:#191204;border:0;border-radius:999px;padding:14px 22px;font:700 16px system-ui,sans-serif;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,.45)}' +
    '#liv-panel{position:fixed;right:18px;bottom:78px;z-index:9999;width:min(380px,calc(100vw - 36px));max-height:min(560px,calc(100vh - 110px));display:flex;flex-direction:column;background:#0b1512;color:#f2f5f3;border:1px solid #c9a227;border-radius:18px;box-shadow:0 16px 40px rgba(0,0,0,.55);font-family:system-ui,sans-serif}' +
    '#liv-panel[hidden]{display:none}' +
    '.liv-p-head{display:flex;gap:12px;align-items:center;padding:16px 18px 8px}' +
    '.liv-p-ava{width:44px;height:44px;border-radius:50%;background:#e8b93c;color:#191204;display:grid;place-items:center;font-weight:900;font-size:20px;flex:0 0 auto}' +
    '.liv-p-role{color:#e8b93c;font-weight:800;letter-spacing:.06em;text-transform:uppercase;font-size:11px}' +
    '.liv-p-head h2{margin:0;font-size:19px}' +
    '#liv-log{padding:8px 18px;overflow-y:auto;font-size:15px;line-height:1.55}' +
    '#liv-log .q{color:#e8b93c;font-weight:700;margin:12px 0 4px}' +
    '#liv-log .a{color:#dfe9e3;margin:0 0 6px}' +
    '.liv-chips{display:flex;flex-wrap:wrap;gap:8px;padding:6px 18px}' +
    '.liv-chips button{background:#101d18;color:#f2f5f3;border:1px solid #1e332a;border-radius:999px;padding:8px 12px;font:600 13px system-ui,sans-serif;cursor:pointer}' +
    '.liv-ask{display:flex;gap:8px;padding:10px 18px 6px}' +
    '.liv-ask input{flex:1;min-width:0;padding:12px;background:#050807;border:1px solid #1e332a;border-radius:10px;color:#f2f5f3;font:inherit}' +
    '.liv-ask button{background:#e8b93c;color:#191204;border:0;border-radius:10px;padding:12px 16px;font-weight:800;cursor:pointer}' +
    '.liv-p-foot{padding:6px 18px 16px;color:#a7b8b0;font-size:14px}' +
    '.liv-p-foot a{color:#e8b93c}';
  document.head.appendChild(css);

  var fab = document.createElement('button');
  fab.id = 'liv-fab';
  fab.type = 'button';
  fab.textContent = 'Talk to Liv';
  fab.setAttribute('aria-haspopup', 'dialog');
  fab.setAttribute('aria-expanded', 'false');

  var panel = document.createElement('section');
  panel.id = 'liv-panel';
  panel.hidden = true;
  panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-label', 'Talk to Liv, your side agent');
  panel.innerHTML =
    '<div class="liv-p-head"><div class="liv-p-ava" aria-hidden="true">L</div><div>' +
    '<div class="liv-p-role">Liv · your side agent</div><h2>Ask me anything</h2></div></div>' +
    '<div id="liv-log" aria-live="polite"><div id="liv-daily-box" hidden><p class="q">Your daily statement</p><p class="a" id="liv-daily-text"></p><p class="a" id="liv-daily-next"></p></div><p class="a">Hi, I am Liv. I know the whole system: your money, your route, your cliffs and floors, OmniSight picks, land, grants, the books, and the foundation. Ask me a question and I will answer in plain complete sentences.</p></div>' +
    '<div class="liv-chips">' +
    '<button type="button" data-q="Liv, what is today?">Today</button>' +
    '<button type="button" data-q="What is my next move?">Next move</button>' +
    '<button type="button" data-q="What do I protect?">Protect</button>' +
    '<button type="button" data-q="Where does my money stand?">My money</button>' +
    '<button type="button" data-q="What cliffs and floors do I protect?">Cliffs and floors</button>' +
    '<button type="button" data-q="What are the picks saying?">Picks</button>' +
    '<button type="button" data-q="Any land or grants?">Land and grants</button>' +
    '</div>' +
    '<form class="liv-ask" id="liv-form"><input id="liv-input" type="text" placeholder="Ask Liv a question…" autocomplete="off" aria-label="Ask Liv a question" />' +
    '<button type="submit">Ask</button></form>' +
    '<p class="liv-p-foot">Stuck? Call or text Nic at <a href="tel:+15615238403">' + NIC + '</a> and a real human takes it from there. ' +
    (inFreedom ? '<a href="' + homeHref + '">OmniSight home</a>' : '<a href="' + freedomHref + '">My Freedom GP$</a>') + '</p>';

  document.body.appendChild(panel);
  document.body.appendChild(fab);

  var log = panel.querySelector('#liv-log');
  var input = panel.querySelector('#liv-input');
  function ask(q) {
    if (!q || !q.trim()) return;
    var qp = document.createElement('p'); qp.className = 'q'; qp.textContent = q.trim();
    var ap = document.createElement('p'); ap.className = 'a'; ap.textContent = answer(q);
    log.appendChild(qp); log.appendChild(ap);
    log.scrollTop = log.scrollHeight;
  }
  function renderDaily(d) {
    d = d || window.LIV_DAILY_STATEMENT;
    var box = panel.querySelector('#liv-daily-box');
    if (!box || !d || !d.daily) return;
    panel.querySelector('#liv-daily-text').textContent = d.daily;
    panel.querySelector('#liv-daily-next').textContent = d.next || '';
    box.hidden = false;
  }
  document.addEventListener('liv-daily', function (e) { renderDaily(e.detail); });
  renderDaily();
  fab.addEventListener('click', function () {
    renderDaily();
    panel.hidden = !panel.hidden;
    fab.setAttribute('aria-expanded', panel.hidden ? 'false' : 'true');
    if (!panel.hidden) input.focus();
  });
  panel.querySelector('#liv-form').addEventListener('submit', function (e) {
    e.preventDefault();
    ask(input.value);
    input.value = '';
  });
  panel.querySelectorAll('[data-q]').forEach(function (b) {
    b.addEventListener('click', function () { ask(b.getAttribute('data-q')); });
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && !panel.hidden) { panel.hidden = true; fab.setAttribute('aria-expanded', 'false'); }
  });
})();
