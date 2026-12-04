// Grants page: NicNacs tiered pipeline (HOT/WARM/COOL/COLD) + generic grant search.
// Data: grants-data.js (window.NICNACS_GRANTS, window.GRANT_DB, window.GRANT_CATEGORIES).
(function () {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  var TIER_ORDER = ['HOT', 'WARM', 'COOL', 'COLD'];
  var TIER_BLURB = {
    SUBMITTED: '📬 SUBMITTED — in the funder\'s hands. Awaiting decision.',
    HOT: '🔥 HOT — apply now. Best fit, deadline approaching.',
    WARM: '🌡️ WARM — strong fit. Get the application ready.',
    COOL: '❄️ COOL — watchlist. Not yet, but keep an eye on it.',
    COLD: '🧊 COLD — weak fit or not eligible yet. Parked, not dead.'
  };

  function daysLeft(iso) {
    if (!iso) return null;
    var ms = new Date(iso + 'T00:00:00') - new Date(new Date().toDateString());
    return Math.round(ms / 86400000);
  }

  function tierCard(g) {
    var submitted = g.tier === 'SUBMITTED';
    var tierCls = submitted ? 'hot' : g.tier.toLowerCase();
    var badgeTxt = submitted ? 'SUBMITTED' : g.tier;
    var dl = daysLeft(g.deadlineISO);
    var dlHtml = '';
    if (dl != null) {
      var cls = dl <= 21 ? 'days-left days-urgent' : 'days-left';
      dlHtml = ' <span class="' + cls + '">(' + (dl < 0 ? Math.abs(dl) + ' days past' : dl + ' days left') + ')</span>';
    }
    var url = (g.url && g.url !== 'unverified') ? g.url : '';
    var link = url
      ? '<p><a href="' + esc(url) + '" target="_blank" rel="noopener">Apply / program page →</a></p>'
      : '';
    return '<div class="card tier-' + tierCls + '">' +
      '<h3><span class="tier-badge ' + tierCls + '">' + badgeTxt + '</span>' + esc(g.name) + '</h3>' +
      '<p class="grant-meta"><span class="lvl-badge">' + esc(g.level) + '</span>' +
      '<strong>' + esc(g.amount) + '</strong> · 📅 ' + esc(g.deadline) + dlHtml + '</p>' +
      '<p><strong>Funds:</strong> ' + esc(g.funds) + '</p>' +
      '<p><strong>Eligibility:</strong> ' + esc(g.eligibility) + '</p>' +
      '<p class="grant-meta"><strong>Status:</strong> ' + esc(g.status) + '</p>' +
      (g.notes ? '<p class="hint">💡 ' + esc(g.notes) + '</p>' : '') +
      link + '</div>';
  }

  function renderTiers() {
    var el = document.getElementById('grants-tiers');
    if (!el) return;
    var grants = (window.NICNACS_GRANTS || []).slice();
    var order = { SUBMITTED: -1, HOT: 0, WARM: 1, COOL: 2, COLD: 3 };
    grants.sort(function (a, b) {
      if (order[a.tier] !== order[b.tier]) return order[a.tier] - order[b.tier];
      var da = a.deadlineISO || '9999', db = b.deadlineISO || '9999';
      return da < db ? -1 : da > db ? 1 : 0;
    });
    var html = '';
    ['SUBMITTED', 'HOT', 'WARM', 'COOL', 'COLD'].forEach(function (t) {
      var list = grants.filter(function (g) { return g.tier === t; });
      if (!list.length) return;
      html += '<h2>' + esc(TIER_BLURB[t]) + '</h2>' + list.map(tierCard).join('');
    });
    el.innerHTML = html || '<p class="hint">No grants in the pipeline right now.</p>';
    document.getElementById('grants-stamp').textContent =
      'Pipeline last reviewed Oct 30, 2026 · ' + grants.length + ' grants tracked. Always confirm deadlines with the funder.';
  }

  // ---------- generic grant search ----------
  var STATES = ['AL','AK','AZ','AR','CA','CO','CT','DE','FL','GA','HI','ID','IL','IN','IA','KS','KY','LA','ME','MD','MA','MI','MN','MS','MO','MT','NE','NV','NH','NJ','NM','NY','NC','ND','OH','OK','OR','PA','RI','SC','SD','TN','TX','UT','VT','VA','WA','WV','WI','WY','DC'];
  var STATE_NAMES = { AL:'Alabama', AK:'Alaska', AZ:'Arizona', AR:'Arkansas', CA:'California', CO:'Colorado', CT:'Connecticut', DE:'Delaware', FL:'Florida', GA:'Georgia', HI:'Hawaii', ID:'Idaho', IL:'Illinois', IN:'Indiana', IA:'Iowa', KS:'Kansas', KY:'Kentucky', LA:'Louisiana', ME:'Maine', MD:'Maryland', MA:'Massachusetts', MI:'Michigan', MN:'Minnesota', MS:'Mississippi', MO:'Missouri', MT:'Montana', NE:'Nebraska', NV:'Nevada', NH:'New Hampshire', NJ:'New Jersey', NM:'New Mexico', NY:'New York', NC:'North Carolina', ND:'North Dakota', OH:'Ohio', OK:'Oklahoma', OR:'Oregon', PA:'Pennsylvania', RI:'Rhode Island', SC:'South Carolina', SD:'South Dakota', TN:'Tennessee', TX:'Texas', UT:'Utah', VT:'Vermont', VA:'Virginia', WA:'Washington', WV:'West Virginia', WI:'Wisconsin', WY:'Wyoming', DC:'District of Columbia' };
  function normCounty(v) {
    return String(v || '').trim().toLowerCase().replace(/\s+county$/, '').replace(/[^a-z0-9 ]/g, '').replace(/\s+/g, ' ');
  }
  function grantCounties(g) {
    return (g.counties || []).map(normCounty);
  }
  function stateMatches(g, state) {
    if (!state) return true;
    var states = g.states || ['national'];
    return states.indexOf('national') !== -1 || states.indexOf(state) !== -1 || states.indexOf(STATE_NAMES[state]) !== -1;
  }
  function stateExact(g, state) {
    var states = g.states || [];
    return !!state && (states.indexOf(state) !== -1 || states.indexOf(STATE_NAMES[state]) !== -1);
  }
  function countyMatches(g, county) {
    if (!county) return true;
    var c = normCounty(county);
    var counties = grantCounties(g);
    if (counties.indexOf(c) !== -1) return true;
    if (counties.indexOf('statewide') !== -1) return true;
    if (!counties.length) return true; // national/statewide grants can still be available in the county; exact county ranks higher
    var hay = [g.name, g.funder, g.blurb, g.level].join(' ').toLowerCase();
    return hay.indexOf(c) !== -1;
  }
  function countyExact(g, county) {
    return !!county && grantCounties(g).indexOf(normCounty(county)) !== -1;
  }
  function geoLabel(g, state, county) {
    if (countyExact(g, county)) return normCounty(county).replace(/\b\w/g, function (m) { return m.toUpperCase(); }) + ' County';
    if (stateExact(g, state)) return STATE_NAMES[state] || state;
    return 'National';
  }
  function geoRank(g, state, county) {
    if (countyExact(g, county)) return 0;
    if (stateExact(g, state)) return 1;
    return 2;
  }
  function amountValue(g) {
    var txt = String(g.amount || '');
    var matches = txt.match(/\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*([kKmMbB])?/g) || [];
    var best = 0;
    matches.forEach(function (m) {
      var parts = m.replace(/[$,\s]/g, '').match(/^([0-9.]+)([kKmMbB])?$/);
      if (!parts) return;
      var n = parseFloat(parts[1]);
      var mult = parts[2] ? ({ k: 1000, K: 1000, m: 1000000, M: 1000000, b: 1000000000, B: 1000000000 }[parts[2]] || 1) : 1;
      best = Math.max(best, n * mult);
    });
    return best;
  }
  function deadlineValue(g) {
    var txt = String(g.deadline || '');
    var dates = [];
    var iso = txt.match(/\b(20\d{2})-(\d{1,2})-(\d{1,2})\b/g) || [];
    iso.forEach(function (d) { dates.push(d); });
    var monthNames = { jan:0, feb:1, mar:2, apr:3, may:4, jun:5, jul:6, aug:7, sep:8, sept:8, oct:9, nov:10, dec:11 };
    var re = /\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d{2})\b/gi;
    var m;
    while ((m = re.exec(txt)) !== null) {
      var mon = monthNames[m[1].toLowerCase().slice(0, 4)] !== undefined ? monthNames[m[1].toLowerCase().slice(0, 4)] : monthNames[m[1].toLowerCase().slice(0, 3)];
      if (mon === undefined) continue;
      var d = new Date(Date.UTC(parseInt(m[3], 10), mon, parseInt(m[2], 10)));
      dates.push(d.toISOString().slice(0, 10));
    }
    if (dates.length) {
      dates.sort();
      var today = new Date().toISOString().slice(0, 10);
      var future = dates.filter(function (d) { return d >= today; });
      return future.length ? future[0] : dates[dates.length - 1];
    }
    if (/rolling|open|now|varies|confirm/i.test(txt)) return '9998-01-01';
    return '9999-12-31';
  }
  function sortScored(scored, sort, state, county) {
    scored.sort(function (a, b) {
      var ga = a.g, gb = b.g;
      if (sort === 'local') {
        var lr = geoRank(ga, state, county) - geoRank(gb, state, county);
        if (lr) return lr;
      }
      if (sort === 'amount-desc') return amountValue(gb) - amountValue(ga) || b.score - a.score;
      if (sort === 'amount-asc') return amountValue(ga) - amountValue(gb) || b.score - a.score;
      if (sort === 'deadline') {
        var da = deadlineValue(ga), db = deadlineValue(gb);
        if (da !== db) return da < db ? -1 : 1;
      }
      if (sort === 'name') return String(ga.name || '').localeCompare(String(gb.name || ''));
      if (sort === 'funder') return String(ga.funder || '').localeCompare(String(gb.funder || '')) || String(ga.name || '').localeCompare(String(gb.name || ''));
      return b.score - a.score || amountValue(gb) - amountValue(ga) || String(ga.name || '').localeCompare(String(gb.name || ''));
    });
    return scored;
  }
  function sortLabel(sort) {
    return ({ best: 'best fit', local: 'local first', 'amount-desc': 'amount high to low', 'amount-asc': 'amount low to high', deadline: 'deadline soonest', name: 'name A-Z', funder: 'funder A-Z' })[sort] || 'best fit';
  }

  var BUSINESS_PROFILES = {
    'long-solutions': {
      label: 'Long Solutions', entity: 'forprofit', state: 'FL', county: 'Palm Beach',
      categories: ['startup', 'tech-innovation', 'social-enterprise', 'workforce', 'retail'],
      keywords: ['software', 'technology', 'digital', 'marketing', 'equipment', 'training', 'small business', 'business investments', 'website'],
      note: 'Long Solutions lane: Florida / Palm Beach for-profit grants for software, marketing, equipment, training, and business growth. Understand first: each result shows why it fits, what could block it, and the next check before deciding.'
    },
    'freedom-gps': {
      label: 'Freedom GP$', entity: 'forprofit', state: 'FL', county: 'Palm Beach',
      categories: ['tech-innovation', 'startup', 'social-enterprise', 'workforce'],
      keywords: ['software', 'digital', 'technology', 'financial', 'platform', 'data', 'training', 'marketing', 'website'],
      note: 'Freedom GP$ lane: software/product grants first — digital readiness, product build, training, marketing, and research-style funding. Results are decision support, not a decision to apply.'
    },
    'omnisight': {
      label: 'OmniSight', entity: 'forprofit', state: 'FL', county: 'Palm Beach',
      categories: ['tech-innovation', 'startup', 'workforce'],
      keywords: ['software', 'data', 'research', 'technology', 'digital', 'training', 'intelligence', 'platform'],
      note: 'OmniSight lane: See It Before It Happens — research, data, software, and training grants that could support the intelligence system. Watch the deadline and research-fit blockers first.'
    },
    'longs': {
      label: 'Longs', entity: 'forprofit', state: 'FL', county: 'Palm Beach',
      categories: ['retail', 'startup', 'social-enterprise'],
      keywords: ['marketing', 'inventory', 'equipment', 'retail', 'brand', 'website', 'social media', 'digital', 'business investments'],
      note: 'Longs lane: retail/product grants for marketing, inventory, equipment, website, and store growth. Local Boynton/Palm Beach items rank first.'
    },
    'nicnacs': {
      label: 'NicNacs', entity: 'nonprofit', state: 'OR', county: 'Josephine',
      categories: ['recycling', 'social-enterprise', 'retail', 'nonprofit-capacity', 'community-development', 'workforce', 'environment'],
      keywords: ['reuse', 'recycling', 'community', 'workforce', 'retail', 'nonprofit', 'local', 'environment'],
      note: 'NicNacs lane: nonprofit reuse, recycling, retail, workforce, and community grants. The NicNacs Grants tab remains the tiered pipeline; this lane checks the generic database for fits.'
    },
    'all': {
      label: 'All grants', entity: 'either', state: '', county: '', categories: [], keywords: [],
      note: 'All grants: full database. Use this only when you want to browse outside the built lanes.'
    }
  };
  var selectedProfile = 'long-solutions';
  function profile() { return BUSINESS_PROFILES[selectedProfile] || BUSINESS_PROFILES.all; }
  function grantText(g) { return [g.name, g.funder, g.blurb, g.level, (g.categories || []).join(' ')].join(' ').toLowerCase(); }
  function restrictedIdentity(g) {
    var cats = g.categories || [];
    var text = [g.name, g.funder, g.blurb].join(' ').toLowerCase();
    if (cats.indexOf('women-owned') !== -1 && /women|woman|female|her\b|womens/.test(text)) return 'women-owned eligibility';
    if (cats.indexOf('veteran-owned') !== -1 && /veteran|military|service member|warrior|heroes/.test(text)) return 'veteran-owned eligibility';
    if (cats.indexOf('minority-owned') !== -1 && /minority|black|hispanic|marginalized|underrepresented|naacp/.test(text)) return 'minority-owned eligibility';
    return '';
  }
  function watchouts(g) {
    var text = grantText(g);
    var out = [];
    var ri = restrictedIdentity(g);
    if (ri) out.push('Check ' + ri + ' first');
    if (/members only|membership/.test(text)) out.push('Membership may be required');
    if (/application fee|\$15|fee/.test(text)) out.push('Fee or paid step may apply');
    if (/cra|cra districts|community redevelopment/.test(text)) out.push('CRA boundary/location rule');
    if (/corridor|military trail|mapped/.test(text)) out.push('Address must be inside the mapped area');
    if (/business tax receipt|btr/.test(text)) out.push('Current Business Tax Receipt needed');
    if (/pre-approved|before the training starts|before training starts/.test(text)) out.push('Training must be approved before it starts');
    if (/sbir|sttr|research/.test(text)) out.push('Research fit/agency topic must be real');
    if (/reimburse|reimbursement/.test(text)) out.push('Reimbursement-style: cash out first, paid back later');
    if (/lease|credit score/.test(text)) out.push('Lease/credit qualifications apply');
    if (/rural/.test(text)) out.push('Rural-area eligibility may block it');
    if (/disaster/.test(text)) out.push('Disaster-triggered or recovery-specific');
    if (!g.url || g.url === 'unverified') out.push('Program link not verified in database');
    return out.slice(0, 3);
  }
  function nextCheck(g) {
    var text = grantText(g);
    if (/business tax receipt|btr/.test(text)) return 'Next check: confirm BTR, Boynton location, one-year rule, and CRA status.';
    if (/corridor|military trail|mapped/.test(text)) return 'Next check: confirm the business address is inside the mapped corridor.';
    if (/pre-approved|before the training starts|before training starts/.test(text)) return 'Next check: confirm the training plan can be approved before training starts.';
    if (/sbir|sttr|research/.test(text)) return 'Next check: confirm the idea matches a real agency research topic.';
    if (/cra|lease|credit score/.test(text)) return 'Next check: confirm CRA boundary, lease, and credit qualifications.';
    var dv = deadlineValue(g);
    if (dv !== '9998-01-01' && dv !== '9999-12-31') return 'Next check: confirm deadline and eligibility with the funder.';
    return 'Next check: confirm it is still open and eligibility fits before spending time.';
  }
  function profileScore(g, prof) {
    if (prof.entity === 'forprofit' && !g.forprofit_eligible) return null;
    if (prof.entity === 'nonprofit' && !g.nonprofit_eligible) return null;
    if (!stateMatches(g, prof.state)) return null;
    if (!countyMatches(g, prof.county)) return null;
    if (restrictedIdentity(g)) return null;
    var cats = g.categories || [];
    var matchedCats = cats.filter(function (c) { return prof.categories.indexOf(c) !== -1; });
    var text = grantText(g);
    var matchedKeys = prof.keywords.filter(function (k) { return text.indexOf(k) !== -1; });
    if (!matchedCats.length && !matchedKeys.length) return null;
    var score = 0;
    if (countyExact(g, prof.county)) score += 30; else if (stateExact(g, prof.state)) score += 20; else score += 8;
    score += matchedCats.length * 8;
    score += matchedKeys.length * 3;
    score += Math.min(10, Math.round(Math.log10(amountValue(g) + 1) * 2));
    var dv = deadlineValue(g);
    if (dv !== '9998-01-01' && dv !== '9999-12-31') {
      var days = Math.round((new Date(dv + 'T00:00:00') - new Date(new Date().toDateString())) / 86400000);
      if (days >= 0 && days <= 30) score += 8; else if (days > 30 && days <= 90) score += 5; else if (days < 0) score -= 10;
    } else if (dv === '9998-01-01') score += 2;
    if (score < 20) return null;
    var why = [];
    if (countyExact(g, prof.county)) why.push(prof.county + ' County fit');
    else if (stateExact(g, prof.state)) why.push((STATE_NAMES[prof.state] || prof.state) + ' fit');
    else why.push('National fit');
    if (matchedCats.length) why.push('Matches ' + matchedCats.slice(0, 3).join(', '));
    if (matchedKeys.length) why.push('Mentions ' + matchedKeys.slice(0, 3).join(', '));
    return { score: score, fit: score >= 45 ? 'Strong fit' : score >= 30 ? 'Possible fit' : 'Stretch', why: why, watch: watchouts(g), next: nextCheck(g) };
  }
  function applyProfile(key, run) {
    selectedProfile = BUSINESS_PROFILES[key] ? key : 'all';
    var prof = profile();
    var catSel = document.getElementById('gs-cat');
    var stateSel = document.getElementById('gs-state');
    var countyEl = document.getElementById('gs-county');
    var ent = document.getElementById('gs-entity');
    var sortSel = document.getElementById('gs-sort');
    if (catSel) catSel.value = '';
    if (stateSel) stateSel.value = prof.state || '';
    if (countyEl) countyEl.value = prof.county || '';
    if (ent) ent.value = prof.entity || 'either';
    if (sortSel) sortSel.value = 'best';
    var note = document.getElementById('gs-profile-note');
    if (note) note.textContent = prof.note;
    document.querySelectorAll('#gs-profiles [data-profile]').forEach(function (b) {
      var active = b.getAttribute('data-profile') === selectedProfile;
      b.classList.toggle('primary', active);
    });
    if (run !== false) runSearch();
  }

  function initSearch() {
    var catSel = document.getElementById('gs-cat');
    var stateSel = document.getElementById('gs-state');
    if (!catSel || !stateSel) return;
    var cats = window.GRANT_CATEGORIES || [];
    var labels = window.GRANT_CATEGORY_LABELS || {};
    catSel.innerHTML = '<option value="">All business types</option>' +
      cats.map(function (c) { return '<option value="' + esc(c) + '">' + esc(labels[c] || c) + '</option>'; }).join('');
    stateSel.innerHTML = '<option value="">— State —</option>' +
      STATES.map(function (s) { return '<option value="' + s + '">' + s + '</option>'; }).join('');
    document.getElementById('gs-go').addEventListener('click', runSearch);
    document.querySelectorAll('#gs-profiles [data-profile]').forEach(function (b) {
      b.addEventListener('click', function () { applyProfile(b.getAttribute('data-profile')); });
    });
    var sortSel = document.getElementById('gs-sort');
    if (sortSel) sortSel.addEventListener('change', runSearch);
    var countyEl = document.getElementById('gs-county');
    if (countyEl) countyEl.addEventListener('keydown', function (e) { if (e.key === 'Enter') runSearch(); });
    var flBtn = document.getElementById('gs-florida');
    if (flBtn) flBtn.addEventListener('click', function () { applyProfile('all', false); stateSel.value = 'FL'; if (countyEl) countyEl.value = ''; var ent = document.getElementById('gs-entity'); if (ent) ent.value = 'either'; runSearch(); });
    var pbBtn = document.getElementById('gs-palm-beach');
    if (pbBtn) pbBtn.addEventListener('click', function () { applyProfile('all', false); stateSel.value = 'FL'; if (countyEl) countyEl.value = 'Palm Beach'; var ent = document.getElementById('gs-entity'); if (ent) ent.value = 'either'; runSearch(); });
    var clearBtn = document.getElementById('gs-clear');
    if (clearBtn) clearBtn.addEventListener('click', function () {
      applyProfile('all', false);
      catSel.value = '';
      stateSel.value = '';
      var countyEl = document.getElementById('gs-county'); if (countyEl) countyEl.value = '';
      var ent = document.getElementById('gs-entity'); if (ent) ent.value = 'either';
      var sortSel = document.getElementById('gs-sort'); if (sortSel) sortSel.value = 'best';
      document.getElementById('gs-results').innerHTML = '';
      document.getElementById('gs-status').textContent = 'Search cleared. Pick a lane, or use the filters.';
      catSel.focus();
    });
    applyProfile('long-solutions');
  }

  function runSearch() {
    var cat = document.getElementById('gs-cat').value;
    var state = document.getElementById('gs-state').value;
    var county = (document.getElementById('gs-county') || {}).value || '';
    var entity = document.getElementById('gs-entity').value;
    var sort = (document.getElementById('gs-sort') || {}).value || 'best';
    var statusEl = document.getElementById('gs-status');
    var resEl = document.getElementById('gs-results');
    var prof = profile();
    var useProfile = selectedProfile !== 'all';
    if (!useProfile && !cat && !state && !county.trim()) { statusEl.textContent = 'Pick a lane, a state or county, or choose a business type.'; return; }

    var db = window.GRANT_DB || [];
    var scored = [];
    db.forEach(function (g) {
      if (useProfile) {
        var ps = profileScore(g, prof);
        if (!ps) return;
        if (cat && (g.categories || []).indexOf(cat) === -1) return;
        scored.push({ g: g, score: ps.score, fit: ps.fit, why: ps.why, watch: ps.watch, next: ps.next });
        return;
      }
      var score = 0;
      if (cat) {
        if ((g.categories || []).indexOf(cat) !== -1) score += 3; else return;
      }
      if (!stateMatches(g, state)) return;
      if (!countyMatches(g, county)) return;
      if (countyExact(g, county)) score += 6;
      else if (stateExact(g, state)) score += 4;
      else score += 1; // national grant available in the selected place
      if (entity === 'nonprofit' && g.nonprofit_eligible) score += 2;
      else if (entity === 'forprofit' && g.forprofit_eligible) score += 2;
      else if (entity === 'either' && (g.nonprofit_eligible || g.forprofit_eligible)) score += 1;
      else return;
      scored.push({ g: g, score: score, fit: score >= 8 ? 'Strong fit' : 'Possible fit', why: [geoLabel(g, state, county) + ' fit'], watch: watchouts(g), next: nextCheck(g) });
    });
    sortScored(scored, sort, state, county);

    if (!scored.length) {
      statusEl.textContent = useProfile ? 'No wheelhouse matches in the database for ' + prof.label + ' yet — try All grants to browse outside the lane.' : 'No matches in the database for that place/combination yet — try All Florida or clear the county.';
      resEl.innerHTML = '';
      return;
    }
    var soon = scored.filter(function (s) { var dv = deadlineValue(s.g); return dv !== '9998-01-01' && dv !== '9999-12-31' && dv >= new Date().toISOString().slice(0, 10) && dv <= new Date(Date.now() + 30 * 86400000).toISOString().slice(0, 10); }).length;
    var rolling = scored.filter(function (s) { return deadlineValue(s.g) === '9998-01-01'; }).length;
    statusEl.textContent = scored.length + ' match' + (scored.length > 1 ? 'es' : '') + (useProfile ? ' in the ' + prof.label + ' lane' : (county.trim() ? ' for ' + county.trim() + ' County' : state ? ' for ' + (STATE_NAMES[state] || state) : '')) + ' — sorted by ' + sortLabel(sort) + '. See It Before It Happens: ' + soon + ' closing within 30 days, ' + rolling + ' rolling/open to confirm. Understand first. Then decide.';
    resEl.innerHTML = scored.slice(0, 50).map(function (s) {
      var g = s.g;
      return '<div class="card"><h3>' + esc(g.name) + '</h3>' +
        '<p class="grant-meta"><span class="lvl-badge">' + esc(s.fit || 'Possible fit') + '</span><span class="lvl-badge">' + esc(g.level) + '</span><span class="lvl-badge">' + esc(geoLabel(g, state, county)) + '</span>' +
        '<strong>' + esc(g.amount) + '</strong> · 📅 ' + esc(g.deadline) + '</p>' +
        '<p><strong>Why it fits:</strong> ' + esc((s.why || []).join(' · ')) + '</p>' +
        ((s.watch && s.watch.length) ? '<p><strong>Watch out:</strong> ' + esc(s.watch.join(' · ')) + '</p>' : '') +
        '<p><strong>' + esc(s.next || nextCheck(g)) + '</strong></p>' +
        '<p>' + esc(g.blurb) + '</p>' +
        '<p class="grant-meta">' + esc(g.funder) +
        (g.nonprofit_eligible && g.forprofit_eligible ? ' · nonprofits & for-profits' :
         g.nonprofit_eligible ? ' · nonprofits' : ' · for-profits') + '</p>' +
        ((g.url && g.url !== 'unverified') ? '<p><a href="' + esc(g.url) + '" target="_blank" rel="noopener">Program page →</a></p>' : '') +
        '</div>';
    }).join('');
  }

  // ---------- tabs + init ----------

  function init() {
    var tN = document.getElementById('tab-nicnacs');
    var tS = document.getElementById('tab-search');
    var pN = document.getElementById('pane-nicnacs');
    var pS = document.getElementById('pane-search');
    function show(which) {
      var nic = which === 'nic';
      tN.classList.toggle('active', nic);
      tS.classList.toggle('active', !nic);
      pN.hidden = !nic;
      pS.hidden = nic;
    }
    if (tN) tN.addEventListener('click', function () { show('nic'); });
    if (tS) tS.addEventListener('click', function () { show('search'); });
    initSearch();
  }

  window.OmniWall.init(function () { renderTiers(); init(); });
})();
