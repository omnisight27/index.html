// Liv — your side agent, everywhere. Click Talk to Liv and ask her anything.
// How Liv speaks (Nic, Dec 29, 2026): she is warm and human, never a robot
// going next, next, next, and she never bosses the client around. She
// understands first — she names the situation, explains the options and why
// each one matters, and then invites the client to choose. She guides the
// client to the exact tab, section, or card, with a button that takes them
// there, and she says where she is taking them and why. She never invents a
// number, she never prints private numbers into a public page, and when she
// is stuck she hands you to Nic, the real human, by call or text.
(function () {
  'use strict';
  if (window.__livTalk) return;
  window.__livTalk = true;

  var NIC = '561-523-8403';
  var inFreedom = /freedom-gps/.test(window.location.pathname);
  var homeHref = inFreedom ? '../index.html' : 'index.html';
  var freedomHref = inFreedom ? 'private.html' : 'freedom-gps/private.html';
  var CLAUSE = 'Your payoff date is based on the numbers you gave us today, and as we add more accurate information together, I will update your date and show you exactly what changed.';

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
  function humanList(items) {
    if (items.length < 2) return items.join('');
    return items.slice(0, -1).join(', ') + ', and ' + items[items.length - 1];
  }
  function signedInPicture() {
    var bits = [];
    if (tile('net_worth')) bits.push('your net worth is sitting at ' + tile('net_worth'));
    if (tile('total_debt')) bits.push('the debt in your route is ' + tile('total_debt'));
    if (tile('debt_free_date')) bits.push('your current debt-free date is ' + tile('debt_free_date'));
    if (tile('interest_saved')) bits.push('your route is already showing ' + tile('interest_saved') + ' of interest saved');
    return bits;
  }

  // A guide is where Liv takes you: a Freedom tab + card, or an OmniSight
  // section. The button under her answer does the walking for you.
  function guide(tab, card, label) { return { tab: tab, card: card, label: label }; }
  function omniGuide(anchor, label) { return { href: homeHref + '#' + anchor, label: label }; }

  var TOPICS = [
    [/bill|subscription|renew|due this month|pay schedule/, function () {
      return { guide: guide('bills', 'Pay schedule', 'Take me to Bills & Subscriptions → Pay schedule'),
        text: 'That is a really good place to look, because the month usually feels heavy when bills and renewals sneak up quietly. In your Bills & Subscriptions tab I keep everything in the order it is paid, so you can see what is coming, what renews on its own, and where you have room to breathe. Some people like to pause a renewal, some would rather leave it and adjust somewhere else, and either way it is your call — I am just here to make the picture clear. Would you like me to take you to the pay schedule so we can look at it together?' };
    }],
    [/income|paycheck|landed|money in|salary|paid/, function () {
      return { guide: guide('moneyin', 'WHAT ACTUALLY LANDED', 'Take me to Money In → What Actually Landed'),
        text: 'I hear you — knowing what actually landed, after tax, is where an honest plan really starts. On your Money In tab I show what posted, what went out, and what was left over, and if the new month has not landed yet I plan gently from your monthly average on file instead of pretending. We can look at the real landed number together, or start from the average if that feels easier today. Shall I take you to Money In and we will see which one fits your situation?' };
    }],
    [/credit score|credit|limit|utilization|heloc/, function () {
      return { guide: guide('credit', 'Your credit picture', 'Take me to Credit → Your credit picture'),
        text: 'Credit can feel personal, so let us look at it calmly and without judgment. On your Credit tab I lay out your picture card by card — balance against limit, and any 0% deadlines coming — because a card running hot can quietly cost you even when you are paying on time. From there the options are usually gentle ones, like easing a balance down or timing a payment differently, and we would talk through why before you chose anything. Would it help if I took you to your credit picture first?' };
    }],
    [/forecast|future|growing|when.*free|debt.free date|how long/, function () {
      return { guide: guide('forecast', 'Forecast', 'Take me to Forecast → Forecast'),
        text: 'It makes sense to ask where this is all heading, because a date you can picture is easier to stay with. Your Forecast tab shows where the route lands if payments hold steady, what is growing, and which deadlines are ahead. ' + CLAUSE + ' If you would like, we can also peek at what changes the date, so you can see your options before deciding anything. Shall we look at your forecast together?' };
    }],
    [/upload|add.*account|connect.*bank|plaid|statement|type it/, function () {
      return { guide: guide('upload', 'Add / Upload', 'Take me to Add / Upload'),
        text: 'Of course, and please do not worry about having perfect numbers — rough numbers are a fine place for us to start together. In Add / Upload you have three easy ways in: type it in yourself, connect your bank read-only through Plaid, or upload a statement or bill. I label live bank numbers versus manual ones account by account, so you always know what you are looking at. Which of those three feels most comfortable for you today?' };
    }],
    [/privacy|hide|private|safe|who sees|hack/, function () {
      return { guide: guide('privacy', 'Privacy & settings', 'Take me to Privacy settings'),
        text: 'That is exactly the right question to ask, and your information deserves that care. Your numbers live behind your own login, only your signed-in records load, and nothing private is printed into the public page itself. In Privacy settings you can hide amounts on open, calm the pages down so sections start closed, and export your numbers to take with you. Would you like me to take you there so you can see the controls yourself?' };
    }],
    [/next move|what.*do|today|now\b|where.*start/, function () {
      var nm = tile('next_move');
      var seen = nm
        ? 'From your signed-in record, the move that stands out right now is ' + nm + ', and I want you to understand why before anything happens: it is the payment that protects your floor and your next deadline at the same time.'
        : 'Let us start by understanding where you stand, because the right move depends on your situation, not on a script.';
      return { guide: guide('dashboard', 'Next Month', 'Take me to Dashboard → Next Month'),
        text: 'I am glad you asked, and we will take this one gentle step at a time — I am not here to boss you around. ' + seen + ' You always have options: we can look at that move together, look at what is due this month first, or just talk through what feels tightest right now. What would feel most helpful to you?' };
    }],
    [/cliff|promo|0%|rate|apr|expire|ends/, function () {
      return { guide: guide('credit', '0% deadlines', 'Take me to Credit → 0% deadlines'),
        text: 'I am really glad we are talking about this early, because a 0% promo ending quietly is one of the easiest ways good progress gets undone. The way we handle it together is to pay those balances down as well as life allows, then sit down two months before each deadline and honestly compare your options: a new 0% transfer, using emergency headroom after you fully understand it, or simply finishing monthly. There is no single right answer — it depends on your cash, your credit, and your comfort. Shall I take you to your 0% deadlines so we can see your dates side by side?' };
    }],
    [/floor|protect|emergency|savings/, function () {
      return { guide: guide('bigpicture', 'Where you stand', 'Take me to Big Picture → Where you stand'),
        text: 'Protecting what keeps you safe matters more to me than any clever move, so let us understand your floors together. Your floors are guardrails — the emergency cushion and the minimums that let you sleep at night — and we never treat them as trading money or route fuel. Once we both see those floors are safe, the choices get calmer: we can look at the next deadline, or simply leave things steady for now. Would you like me to show you where you stand in the Big Picture?' };
    }],
    [/money|net worth|balance|account|debt|owe|route|payoff/, function () {
      var bits = signedInPicture();
      if (bits.length) return { guide: guide('dashboard', 'Reduce Your Debt', 'Take me to Dashboard → Reduce Your Debt'),
        text: 'Thank you for trusting me with this — let me share what I can see in your private record, in plain words. Right now ' + humanList(bits) + '. ' + CLAUSE + ' From here, we could walk your route together to see the order debts fall, or stay on the dashboard and just sit with the picture for a moment. Which would you prefer?' };
      return { guide: guide('dashboard', 'Reduce Your Debt', 'Take me to my private Freedom dashboard'),
        text: 'I would love to walk through your numbers with you, account by account and line by line, and I will never invent a number to fill a gap. Your working numbers live privately behind your login, so once you are signed in I can see the same picture you see and explain what it means for your situation. Shall I take you to your private dashboard so we can look together?' };
    }],
    [/pick|trade|trading|stock|crypto|bitcoin|btc|market|buy|sell|coinbase|etf|bond|fund/, function () {
      var now = pageText('now-decision'), status = pageText('hero-status');
      var lead = now ? 'Here is what OmniSight is seeing at this moment: ' + now + ' ' : (status ? 'Here is how OmniSight is reading things right now: ' + status + ' ' : 'Let us look at what the market is actually doing before either of us forms an opinion. ');
      return { guide: omniGuide('ranked-decisions', 'Take me to OmniSight → Ranked decisions'),
        text: lead + 'The reason I show you the reading first is that every pick, and every pass, gets graded against simply holding, across crypto, stocks, ETFs, bonds, and funds — so you can see whether acting would truly help you. We learn on paper first, your floors stay protected, and a live trade only ever happens when Nic himself says so, in his exact direction. Would you like me to take you to the ranked decisions so we can read them together?' };
    }],
    [/land|lot|acre|property|real estate|rental|house/, function () {
      return { guide: omniGuide('foresight', 'Take me to OmniSight → Foresight'),
        text: 'Land can be a beautiful door, and it can also hide expensive surprises, so we look at it with both hope and care. OmniSight watches parcels under $50,000 and grades each one pass, watch, or reject on cash to clear, exit, flood, wetlands, access, septic or well, and title — because the cheapest parcel is not always the kindest one to own. Only a clean pass ever comes to Nic, and nothing is ever bid on without his exact approval. Shall I take you to OmniSight foresight so you can see how we read these?' };
    }],
    [/grant|contract|government|city|marketing/, function () {
      return { guide: omniGuide('foresight', 'Take me to OmniSight → Foresight'),
        text: 'Grants and contracts are worth exploring, and I want to protect you while we do, so our house rule is simple: no spending before written approval, ever. We only chase doors you genuinely qualify for, we keep the paperwork clean, and we rank each door in honest bottom-line dollars next to your other options. That way you choose with your eyes open. Would you like to see how OmniSight lays those doors out?' };
    }],
    [/book|blood|long road|story|assington|author|coloring|read.along/, function () {
      return { guide: null,
        text: 'Oh, I love that you asked about the books, because they are the heart underneath all of this. The Blood of Assington and The Long Road tell four livers and one life, still breathing, and Blood opens with a letter to Michael before the introduction — a father handing his son the story. The Larry series, with coloring books and read-alongs, carries that same heart to little ones. Nic lived every word, which is why the story sells itself. Is there a part of the story you would like to hear more about?' };
    }],
    [/foundation|liver|larry|transplant|donat|charity|nonprofit/, function () {
      return { guide: { href: 'https://omnisight27.github.io/long-liver-foundation/', label: 'Take me to the Long Liver Foundation site' },
        text: 'Larry has a way of making hard things feel human, does he not? The Long Liver Foundation is helping people help people — transplant families before, during, and after, caregivers, mentorship, and youth — with Larry the Liver as its smiling face. The foundation is filed in Florida and its IRS determination is still pending, so donations stay closed until that letter and Florida approval are in hand, because doing this cleanly matters. Would you like me to take you to the foundation site to meet Larry and the family?' };
    }],
    [/freedom|gps|sign in|login|client/, function () {
      return { guide: guide('dashboard', 'Reduce Your Debt', 'Take me to my Freedom GP$ dashboard'),
        text: 'Freedom GP$ is your own private dashboard, the same full system every client gets behind their own login, and I am your side agent inside it. My job is not to hand you orders — it is to help you understand where you stand, explain your options and why, and let you choose the move that fits your life. Your numbers are yours only, and nobody else sees them. Shall we open your dashboard together?' };
    }],
    [/omnisight|wealth|door|opportunit/, function () {
      return { guide: omniGuide('ranked-decisions', 'Take me to OmniSight → Ranked decisions'),
        text: 'Think of OmniSight as the eyes and Freedom GP$ as the heart, if that helps. OmniSight watches what is happening across picks, land, grants, contracts, cash yields, real estate, and business doors, and then we sit together in Freedom and ask what it means for you, specifically. Understand first, then decide — that order protects you. Would you like to see what OmniSight is seeing right now?' };
    }],
    [/price|cost|charge|trial|how much/, function () {
      return { guide: null,
        text: 'That is a fair question, and you deserve a straight, unhurried answer from a real human. Nic walks through the exact terms with you personally before anything is ever agreed, with nothing hidden and no small print, because the whole point here is getting people out of debt, not deeper into it. If you would like, call or text Nic at ' + NIC + ' and he will talk it through with you himself. Would that be alright?' };
    }],
    [/who are you|liv|agent|human|nic/, function () {
      return { guide: null,
        text: 'I am Liv, your side agent, and I am here to walk beside you through the system every day — explaining, guiding, and never bossing you around. Nic is the real human behind all of this, the one who lived the story and who promotes, sells, and consults in person. Whenever I reach the edge of what I can answer cleanly, I hand you straight to him by call or text at ' + NIC + '. What is on your mind today?' };
    }],
    [/help|stuck|confus|lost|scared|overwhelm|worried/, function () {
      return { guide: guide('dashboard', 'Next Month', 'Take me to Dashboard → Next Month'),
        text: 'I am right here with you, and it is completely okay to feel stuck — money stress is heavy, and you do not have to carry it alone. Let us slow down together: first we understand where you stand, then we look at what keeps you safe, and only then do we talk about options, at your pace. And if at any point you would rather talk to a real human, call or text Nic at ' + NIC + ' and he will take it from there with care. What part feels heaviest right now?' };
    }]
  ];

  function answer(q) {
    var s = String(q || '').toLowerCase();
    for (var i = 0; i < TOPICS.length; i++) {
      if (TOPICS[i][0].test(s)) return TOPICS[i][1]();
    }
    return { guide: null,
      text: 'That is a good question, and I would rather be honest with you than guess. I know your money, your route, your cliffs and floors, OmniSight picks, land, grants, the books, and the foundation really well, so ask me about any of those and I will guide you to the exact place. For anything beyond that, call or text Nic at ' + NIC + ' and a real human will take it from there. What would you like to explore first?' };
  }

  // Walk the client to the exact tab and card, open it, and show them where
  // they landed. On OmniSight, guide links carry the tab and card into the
  // private Freedom page, which opens them on arrival.
  function goGuide(g) {
    if (!g) return;
    if (g.href) { window.location.href = g.href; return; }
    if (!inFreedom) {
      window.location.href = freedomHref + '?tab=' + encodeURIComponent(g.tab) + '&card=' + encodeURIComponent(g.card || '');
      return;
    }
    var tabBtn = document.querySelector('.tab[data-tab="' + g.tab + '"]');
    if (tabBtn) tabBtn.click();
    panel.hidden = true;
    fab.setAttribute('aria-expanded', 'false');
    setTimeout(function () {
      var panelEl = document.querySelector('[data-panel="' + g.tab + '"]');
      if (!panelEl) return;
      var heads = panelEl.querySelectorAll('h2, h3');
      for (var i = 0; i < heads.length; i++) {
        if (g.card && heads[i].textContent.indexOf(g.card) >= 0) {
          var card = heads[i].closest('.dashcard, .subcard, .card') || heads[i];
          var detail = card.querySelector(':scope > div[hidden]');
          if (detail) detail.hidden = false;
          card.scrollIntoView({ behavior: 'smooth', block: 'start' });
          card.classList.add('liv-guided');
          setTimeout(function () { card.classList.remove('liv-guided'); }, 2600);
          return;
        }
      }
      panelEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 60);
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
    '.liv-guide{display:block;margin:6px 0 12px;background:#e8b93c;color:#191204;border:0;border-radius:999px;padding:10px 16px;font:700 14px system-ui,sans-serif;cursor:pointer;text-align:left}' +
    '.liv-guided{outline:3px solid #e8b93c !important;outline-offset:3px;transition:outline-color .4s}' +
    '.liv-chips{display:flex;flex-wrap:wrap;gap:8px;padding:6px 18px}' +
    '.liv-chips button{background:#101d18;color:#f2f5f3;border:1px solid #1e332a;border-radius:999px;padding:8px 12px;font:600 13px system-ui,sans-serif;cursor:pointer}' +
    '.liv-ask{display:flex;gap:8px;padding:10px 18px 6px}' +
    '.liv-ask input{flex:1;min-width:0;padding:12px;background:#050807;border:1px solid #1e332a;border-radius:10px;color:#f2f5f3;font:inherit}' +
    '.liv-ask button{background:#e8b93c;color:#191204;border:0;border-radius:10px;padding:12px 16px;font-weight:800;cursor:pointer}' +
    '.liv-p-foot{padding:6px 18px 16px;color:#a7b8b0;font-size:14px}' +
    '.liv-p-foot a{color:#e8b93c}' +
    '.liv-p-min{margin-left:auto;display:flex;gap:8px}' +
    '.liv-p-min button{width:40px;height:40px;border-radius:50%;border:1px solid #1e332a;background:#101d18;color:#f2f5f3;font-size:20px;line-height:1;cursor:pointer}' +
    '@media (max-width:640px){#liv-panel{left:0;right:0;bottom:0;width:100%;max-height:58vh;border-radius:20px 20px 0 0;border-left:0;border-right:0;border-bottom:0}#liv-fab{right:14px;bottom:14px;padding:12px 18px;font-size:15px}.liv-p-head{padding:12px 16px 4px}#liv-log{padding:6px 16px}.liv-chips{padding:4px 16px}.liv-ask{padding:8px 16px 4px}.liv-p-foot{padding:4px 16px 12px}}';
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
    '<div class="liv-p-role">Liv · your side agent</div><h2>I am here with you</h2></div>' +
    '<div class="liv-p-min"><button type="button" id="liv-min" aria-label="Minimize Liv to see the page">–</button><button type="button" id="liv-close" aria-label="Close Liv">×</button></div></div>' +
    '<div id="liv-log" aria-live="polite"><div id="liv-daily-box" hidden><p class="q">Your daily statement</p><p class="a" id="liv-daily-text"></p><p class="a" id="liv-daily-next"></p></div><p class="a">Hi, I am Liv, and I am glad you are here. I know your money, your route, your cliffs and floors, and the wider OmniSight picture, and my job is to help you understand it all and choose what fits your life — never to boss you around. Ask me anything, and I will guide you to the exact place and explain why.</p></div>' +
    '<div class="liv-chips">' +
    '<button type="button" data-q="Liv, how am I doing today?">How am I doing today?</button>' +
    '<button type="button" data-q="What could my next move be?">What could my next move be?</button>' +
    '<button type="button" data-q="What keeps me safe?">What keeps me safe?</button>' +
    '<button type="button" data-q="Where does my money stand?">Where does my money stand?</button>' +
    '<button type="button" data-q="What bills are coming this month?">Bills this month</button>' +
    '<button type="button" data-q="What are the picks saying?">What are the picks saying?</button>' +
    '<button type="button" data-q="Any land or grants worth a look?">Land and grants</button>' +
    '</div>' +
    '<form class="liv-ask" id="liv-form"><input id="liv-input" type="text" placeholder="Ask Liv a question…" autocomplete="off" aria-label="Ask Liv a question" />' +
    '<button type="submit">Ask</button></form>' +
    '<p class="liv-p-foot">Would you rather talk to a real human? Call or text Nic at <a href="tel:+15615238403">' + NIC + '</a> and he will take it from there with care. ' +
    (inFreedom ? '<a href="' + homeHref + '">OmniSight home</a>' : '<a href="' + freedomHref + '">My Freedom GP$</a>') + '</p>';

  document.body.appendChild(panel);
  document.body.appendChild(fab);

  var log = panel.querySelector('#liv-log');
  var input = panel.querySelector('#liv-input');
  function ask(q) {
    if (!q || !q.trim()) return;
    var qp = document.createElement('p'); qp.className = 'q'; qp.textContent = q.trim();
    var res = answer(q);
    var ap = document.createElement('p'); ap.className = 'a'; ap.textContent = res.text;
    log.appendChild(qp); log.appendChild(ap);
    if (res.guide) {
      var gb = document.createElement('button');
      gb.type = 'button'; gb.className = 'liv-guide'; gb.textContent = res.guide.label + ' →';
      gb.addEventListener('click', function () { goGuide(res.guide); });
      log.appendChild(gb);
    }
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
  function minimizeLiv() { panel.hidden = true; fab.setAttribute('aria-expanded', 'false'); fab.focus(); }
  panel.querySelector('#liv-min').addEventListener('click', minimizeLiv);
  panel.querySelector('#liv-close').addEventListener('click', minimizeLiv);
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
