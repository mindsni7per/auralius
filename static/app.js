const $ = (s, r=document) => r.querySelector(s);
const $$ = (s, r=document) => [...r.querySelectorAll(s)];
const S = { gid: null, guild: null };
const NAV = [
  ["overview","Overview"],["leveling","Leveling"],["members","Members"],
  ["leaderboard","Leaderboard"],["rewards","Rewards"],["welcome","Welcome"],
  ["loa","LOA"],["tickets","Tickets"],["logs","Logs"],["commands","Commands"],
  ["settings","Settings"],["audit","Audit"],["maintenance","Maintenance"],
];

$("#theme").onclick = () => {
  const d = document.documentElement;
  d.dataset.theme = d.dataset.theme === "dark" ? "light" : "dark";
  localStorage.theme = d.dataset.theme;
};
if (localStorage.theme) document.documentElement.dataset.theme = localStorage.theme;

async function api(path, opts={}) {
  const r = await fetch(path, {credentials:"same-origin", ...opts,
    headers:{"Content-Type":"application/json", ...(opts.headers||{})}});
  if (r.status === 401) { location.reload(); return; }
  if (!r.ok) throw new Error(await r.text());
  return r.status === 204 ? null : r.json();
}

function renderNav(gid) {
  $("#nav").innerHTML = NAV.map(([id,label]) =>
    `<a href="#${id}${gid?`?server=${gid}`:""}" data-sec="${id}">${label}</a>`).join("");
}

async function loadServers() {
  const target = $("#servers");
  if (!target) return;
  try {
    const list = await api("/api/servers");
    target.innerHTML = list.length
      ? list.map(g => `<a class="server" href="#overview?server=${g.id}">
          ${g.icon?`<img src="${g.icon}">`:`<div class="server-fallback">${g.name[0]}</div>`}
          <span>${g.name}</span></a>`).join("")
      : "<p>No servers where you have Administrator and where the bot is present.</p>";
  } catch (error) {
    target.innerHTML = `
    <p>Failed to load servers.</p>
    <button onclick="location.reload()">Retry</button>
  `;
    console.error("Failed to load servers:", error);
  }
}

async function loadGuild(gid) {
  S.gid = gid;
  S.guild = (await api("/api/servers")).find(g => g.id === gid);
  if (!S.guild) { $("#content").innerHTML = "<p>You don't administer that server.</p>"; return; }
  renderNav(gid);
  route();
}

const PAGES = {
  overview: async () => `
    <h2>${S.guild.name}</h2>
    <p class="muted">Member count: ${S.guild.member_count ?? "—"}</p>
    <div class="grid">
      <a class="card" href="#leveling?server=${S.gid}"><h3>Leveling</h3><p>XP, rewards, voice, boosts.</p></a>
      <a class="card" href="#members?server=${S.gid}"><h3>Members</h3><p>Give, take and reset XP.</p></a>
      <a class="card" href="#welcome?server=${S.gid}"><h3>Welcome</h3><p>Join cards and messages.</p></a>
      <a class="card" href="#loa?server=${S.gid}"><h3>LOA</h3><p>Requests, approvers, log.</p></a>
      <a class="card" href="#tickets?server=${S.gid}"><h3>Tickets</h3><p>Panel, transcripts, logs.</p></a>
      <a class="card" href="#settings?server=${S.gid}"><h3>Settings</h3><p>Prefix, logs, toggles.</p></a>
    </div>`,

  leveling: async () => {
    const c = await api(`/api/guilds/${S.gid}/levels`);
    const roles = await api(`/api/guilds/${S.gid}/roles`);
    const chans = await api(`/api/guilds/${S.gid}/channels`);
    return `<h2>Leveling</h2>
      <form id="lv" class="form">
        <label>Enabled <input type="checkbox" name="enabled" ${c.enabled?"checked":""}></label>
        <label>XP min <input type="number" name="xp_min" value="${c.xp_min}"></label>
        <label>XP max <input type="number" name="xp_max" value="${c.xp_max}"></label>
        <label>Cooldown (s) <input type="number" name="cooldown" value="${c.cooldown}"></label>
        <label>Multiplier <input type="number" step="0.1" name="multiplier" value="${c.multiplier}"></label>
        <label>Voice XP <input type="checkbox" name="voice" ${c.voice?"checked":""}></label>
        <label>Voice min <input type="number" name="voice_min" value="${c.voice_min}"></label>
        <label>Voice max <input type="number" name="voice_max" value="${c.voice_max}"></label>
        <label>Stack <input type="checkbox" name="stack" ${c.stack?"checked":""}></label>
        <label>Level-up channel
          <select name="channel"><option value="">Where people chat</option>
          ${chans.map(x=>`<option value="${x.id}" ${x.id===c.channel?"selected":""}>#${x.name}</option>`).join("")}
          </select></label>
        <label>Log channel
          <select name="log_channel"><option value="">None</option>
          ${chans.map(x=>`<option value="${x.id}" ${x.id===c.log_channel?"selected":""}>#${x.name}</option>`).join("")}
          </select></label>
        <label>Message <input name="message" value="${(c.message??"").replace(/"/g,"&quot;")}"></label>
        <button class="btn gold" type="submit">Save</button>
      </form>
      <h3>Reward roles</h3>
      <table class="tbl"><thead><tr><th>Level</th><th>Role</th><th></th></tr></thead>
      <tbody>${Object.entries(c.rewards||{}).sort((a,b)=>a[0]-b[0]).map(([lv,rid])=>`
        <tr><td>${lv}</td><td>${roles.find(r=>r.id===rid)?.name ?? rid}${roles.find(r=>r.id===rid)?.above_bot?" ⚠":""}</td>
        <td><button class="btn small danger" data-unreward="${lv}">Remove</button></td></tr>`).join("")}</tbody></table>
      <form id="addreward" class="inline">
        <input type="number" name="level" placeholder="Level" min="1" max="200">
        <select name="role">${roles.map(r=>`<option value="${r.id}" ${r.above_bot?"data-warn":""}>${r.name}${r.above_bot?" ⚠":""}</option>`).join("")}</select>
        <button class="btn gold small" type="submit">Add</button>
      </form>
      <h3>Bonus roles</h3>
      <table class="tbl">${Object.entries(c.bonus||{}).map(([rid,mult])=>`
        <tr><td>${roles.find(r=>r.id===rid)?.name ?? rid}</td><td>${mult}×</td>
        <td><button class="btn small danger" data-unbonus="${rid}">Remove</button></td></tr>`).join("")}</table>
      <form id="addbonus" class="inline">
        <select name="role">${roles.map(r=>`<option value="${r.id}">${r.name}</option>`).join("")}</select>
        <input type="number" step="0.1" name="multiplier" placeholder="1.5">
        <button class="btn gold small" type="submit">Add</button>
      </form>
      <h3>Ignored</h3>
      <form id="ignored" class="inline">
        <select name="type"><option value="ignored_channels">Channel</option><option value="ignored_roles">Role</option></select>
        <select name="id">
          <optgroup label="Channels">${chans.map(x=>`<option value="${x.id}" data-type="ignored_channels">#${x.name}</option>`).join("")}</optgroup>
          <optgroup label="Roles">${roles.map(r=>`<option value="${r.id}" data-type="ignored_roles">${r.name}</option>`).join("")}</optgroup>
        </select>
        <button class="btn gold small" type="submit">Toggle</button>
      </form>
      <p>Channels: ${(c.ignored_channels||[]).join(", ")||"none"}</p>
      <p>Roles: ${(c.ignored_roles||[]).join(", ")||"none"}</p>`;
  },

  members: async () => {
    const c = await api(`/api/guilds/${S.gid}/levels`);
    const users = c.users || {};
    return `<h2>Members</h2>
      <input id="search" placeholder="Search by user ID…">
      <table class="tbl"><thead><tr><th>User ID</th><th>XP</th><th>Actions</th></tr></thead><tbody id="mtb">
        ${Object.entries(users).map(([uid,u])=>`<tr data-uid="${uid}">
          <td>${uid}</td><td>${u.xp}</td>
          <td><button class="btn small" data-give>Give</button>
              <button class="btn small" data-take>Take</button>
              <button class="btn small" data-set>Set XP</button>
              <button class="btn small danger" data-reset>Reset</button></td></tr>`).join("")}
      </tbody></table>
      <button id="resetall" class="btn danger">Reset everyone (confirm)</button>`;
  },

  leaderboard: async () => {
    const c = await api(`/api/guilds/${S.gid}/levels`);
    const rows = Object.entries(c.users||{}).sort((a,b)=>b[1].xp-a[1].xp).slice(0,100);
    return `<h2>Leaderboard</h2><table class="tbl"><thead><tr><th>#</th><th>User</th><th>XP</th></tr></thead>
      <tbody>${rows.map(([uid,u],i)=>`<tr><td>${i+1}</td><td>${uid}</td><td>${u.xp}</td></tr>`).join("")}</tbody></table>`;
  },

  rewards: async () => {
    const c = await api(`/api/guilds/${S.gid}/levels`);
    const roles = await api(`/api/guilds/${S.gid}/roles`);
    return `<h2>Rewards</h2>
      <p>Each level above gives the chosen role. Roles at or above the bot's top role are marked ⚠.</p>
      <ul class="list">${Object.entries(c.rewards||{}).sort((a,b)=>a[0]-b[0]).map(([lv,rid])=>{
        const r = roles.find(x=>x.id===rid);
        return `<li>Level ${lv} → ${r?.name ?? rid} ${r?.above_bot?"⚠":""}</li>`;
      }).join("")}</ul>`;
  },

  welcome: async () => {
    const c = await api(`/api/guilds/${S.gid}/welcome`).catch(()=>({}));
    const chans = await api(`/api/guilds/${S.gid}/channels`);
    return `<h2>Welcome</h2>
      <form id="wc" class="form">
        <label>Enabled <input type="checkbox" name="enabled" ${c.enabled?"checked":""}></label>
        <label>Channel
          <select name="channel"><option value="">None</option>
          ${chans.map(x=>`<option value="${x.id}" ${x.id===c.channel?"selected":""}>#${x.name}</option>`).join("")}
          </select></label>
        <label>Message <textarea name="message" rows="3">${c.message||"Welcome {mention} to {server}!"}</textarea></label>
        <label>Card accent
          <select name="accent">
            <option value="gold" ${c.accent==="gold"?"selected":""}>Gold</option>
            <option value="silver" ${c.accent==="silver"?"selected":""}>Silver</option>
          </select></label>
        <button class="btn gold" type="submit">Save</button>
      </form>
      <p class="muted">Placeholders: {mention}, {user}, {server}, {count}.</p>`;
  },

  loa: async () => {
    const c = await api(`/api/guilds/${S.gid}/loa`).catch(()=>({}));
    const roles = await api(`/api/guilds/${S.gid}/roles`);
    const chans = await api(`/api/guilds/${S.gid}/channels`);
    return `<h2>Leave of Absence</h2>
      <form id="loa" class="form">
        <label>Enabled <input type="checkbox" name="enabled" ${c.enabled?"checked":""}></label>
        <label>Requests channel
          <select name="channel">${chans.map(x=>`<option value="${x.id}" ${x.id===c.channel?"selected":""}>#${x.name}</option>`).join("")}</select></label>
        <label>Log channel
          <select name="log">${chans.map(x=>`<option value="${x.id}" ${x.id===c.log?"selected":""}>#${x.name}</option>`).join("")}</select></label>
        <label>Approver role
          <select name="approverole">${roles.map(r=>`<option value="${r.id}" ${r.id===c.approverole?"selected":""}>${r.name}</option>`).join("")}</select></label>
        <label>Max days <input type="number" name="maxdays" value="${c.maxdays??30}"></label>
        <label>Tag <input name="tag" value="${c.tag??"LOA"}"></label>
        <button class="btn gold" type="submit">Save</button>
      </form>`;
  },

  tickets: async () => {
    const c = await api(`/api/guilds/${S.gid}/tickets`).catch(()=>({}));
    const chans = await api(`/api/guilds/${S.gid}/channels`);
    const roles = await api(`/api/guilds/${S.gid}/roles`);
    return `<h2>Tickets</h2>
      <form id="tc" class="form">
        <label>Enabled <input type="checkbox" name="enabled" ${c.enabled?"checked":""}></label>
        <label>Panel channel
          <select name="panel_channel">${chans.map(x=>`<option value="${x.id}" ${x.id===c.panel_channel?"selected":""}>#${x.name}</option>`).join("")}</select></label>
        <label>Log channel
          <select name="log_channel">${chans.map(x=>`<option value="${x.id}" ${x.id===c.log_channel?"selected":""}>#${x.name}</option>`).join("")}</select></label>
        <label>Support role
          <select name="support_role">${roles.map(r=>`<option value="${r.id}" ${r.id===c.support_role?"selected":""}>${r.name}</option>`).join("")}</select></label>
        <label>Panel title <input name="panel_title" value="${c.panel_title||"Open a ticket"}"></label>
        <label>Panel description <textarea name="panel_description" rows="3">${c.panel_description||"Press the button below to open a ticket."}</textarea></label>
        <button class="btn gold" type="submit">Save</button>
      </form>`;
  },

  logs: async () => {
    const c = await api(`/api/guilds/${S.gid}/logs`).catch(()=>({}));
    const chans = await api(`/api/guilds/${S.gid}/channels`);
    return `<h2>Logs</h2>
      <form id="lg" class="form">
        ${["messages","invites","members","channels","roles","voice","commands"].map(k=>`
          <label>${k} log
            <select name="${k}"><option value="">None</option>
            ${chans.map(x=>`<option value="${x.id}" ${x.id===c[k]?"selected":""}>#${x.name}</option>`).join("")}
            </select></label>`).join("")}
        <button class="btn gold" type="submit">Save</button>
      </form>`;
  },

  commands: async () => {
    const cats = await (await fetch("/static/commands.json")).json();
    return `<h2>Commands</h2>
      ${Object.entries(cats).map(([cat,items])=>`<h3>${cat}</h3>
        <table class="tbl">${items.map(([cmd,desc])=>`<tr><td><code>${cmd}</code></td><td>${desc}</td></tr>`).join("")}</table>`).join("")}`;
  },

  settings: async () => {
    const c = await api(`/api/guilds/${S.gid}/features`).catch(()=>({}));
    return `<h2>Settings</h2>
      <form id="ft" class="form">
        <label>Prefix <input name="prefix" value="${c.prefix||"a!"}"></label>
        <label>Embed color <input name="color" value="${c.color||"#F0B92B"}"></label>
        <label>Maintenance mode <input type="checkbox" name="maintenance" ${c.maintenance?"checked":""}></label>
        <button class="btn gold" type="submit">Save</button>
      </form>
      <h3>Export</h3>
      <a class="btn ghost" href="/api/guilds/${S.gid}/export" download>Download levels JSON</a>`;
  },

  audit: async () => {
    const rows = await api(`/api/guilds/${S.gid}/audit`);
    return `<h2>Audit log</h2>
      <table class="tbl"><thead><tr><th>When</th><th>Who</th><th>Field</th></tr></thead>
      <tbody>${rows.map(r=>`<tr><td>${new Date(r.ts*1000).toLocaleString()}</td><td>${r.actor}</td><td>${r.field}</td></tr>`).join("")}</tbody></table>`;
  },

  maintenance: async () => {
    const h = await api("/api/health");
    return `<h2>Status</h2>
      <p class="status ${h.ok?"ok":"bad"}">${h.ok?"Bot online":"Bot offline"}</p>
      <p>${h.user?`Logged in as ${h.user}`:""}</p>
      <p>Servers: ${h.guilds ?? 0}</p>
      <p>If the bot is offline, changes will fail and the dashboard shows them as unsaved.</p>`;
  },

  privacy: async () => `<h2>Privacy Policy</h2>
    <p>Auralius stores only: your Discord user id (for login), the server id you configure, and any settings you save for that server. No message content is stored. Sessions live in server memory only.</p>`,

  terms: async () => `<h2>Terms of Service</h2>
    <p>Use of Auralius is at your own risk. Misconfiguring the bot is your responsibility. To delete your server's data, remove the bot — the guild id is dropped on leave.</p>`,
};

async function route() {
  if (!$("#server-picker") || !$("#content")) return;
  const hash = location.hash.replace(/^#/, "") || "overview";
  const [sec, qs] = hash.split("?");
  const gid = new URLSearchParams(qs||"").get("server");
  if (gid && gid !== S.gid) return loadGuild(gid);
  if (!S.gid) {
    $("#server-picker").classList.remove("hidden");
    $("#content").classList.add("hidden");
    return;
  }
  $("#server-picker").classList.add("hidden");
  $("#content").classList.remove("hidden");
  $("#content").innerHTML = await (PAGES[sec]||PAGES.overview)();
  wire(sec);
  $$("#nav a").forEach(a=>a.classList.toggle("active", a.dataset.sec===sec));
}

function wire(sec) {
  const form = $("#content form");
  if (form && ["leveling","welcome","loa","tickets","logs","settings"].includes(sec)) {
    form.onsubmit = async e => {
      e.preventDefault();
      const body = Object.fromEntries(new FormData(form).entries());
      for (const k of [...form.elements]) if (k.type === "checkbox") body[k.name] = k.checked;
      const map = {leveling:"levels", welcome:"welcome", loa:"loa", tickets:"tickets", logs:"logs", settings:"features"};
      await api(`/api/guilds/${S.gid}/${map[sec]}`, {method:"PUT", body:JSON.stringify(body)});
      alert("Saved.");
    };
  }
  $("#addreward")?.addEventListener("submit", async e => {
    e.preventDefault();
    const c = await api(`/api/guilds/${S.gid}/levels`);
    const fd = new FormData(e.target);
    c.rewards = c.rewards || {}; c.rewards[fd.get("level")] = fd.get("role");
    await api(`/api/guilds/${S.gid}/levels`, {method:"PUT", body:JSON.stringify(c)});
    route();
  });
  $$("#content [data-unreward]").forEach(b => b.onclick = async () => {
    const c = await api(`/api/guilds/${S.gid}/levels`);
    delete c.rewards[b.dataset.unreward];
    await api(`/api/guilds/${S.gid}/levels`, {method:"PUT", body:JSON.stringify(c)});
    route();
  });
  $("#addbonus")?.addEventListener("submit", async e => {
    e.preventDefault();
    const c = await api(`/api/guilds/${S.gid}/levels`);
    const fd = new FormData(e.target);
    c.bonus = c.bonus || {}; c.bonus[fd.get("role")] = parseFloat(fd.get("multiplier"));
    await api(`/api/guilds/${S.gid}/levels`, {method:"PUT", body:JSON.stringify(c)});
    route();
  });
  $$("#content [data-unbonus]").forEach(b => b.onclick = async () => {
    const c = await api(`/api/guilds/${S.gid}/levels`);
    delete c.bonus[b.dataset.unbonus];
    await api(`/api/guilds/${S.gid}/levels`, {method:"PUT", body:JSON.stringify(c)});
    route();
  });
  $("#ignored")?.addEventListener("submit", async e => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const c = await api(`/api/guilds/${S.gid}/levels`);
    const t = fd.get("type"), id = fd.get("id");
    c[t] = c[t] || [];
    c[t] = c[t].includes(id) ? c[t].filter(x=>x!==id) : [...c[t], id];
    await api(`/api/guilds/${S.gid}/levels`, {method:"PUT", body:JSON.stringify(c)});
    route();
  });
  if (sec === "members") {
    const update = async (uid, fn) => {
      const c = await api(`/api/guilds/${S.gid}/levels`);
      c.users = c.users || {};
      fn(c.users, uid);
      await api(`/api/guilds/${S.gid}/levels`, {method:"PUT", body:JSON.stringify(c)});
      route();
    };
    $$("#mtb [data-give]").forEach(b => b.onclick = () => {
      const uid = b.closest("tr").dataset.uid;
      const n = parseInt(prompt("XP to give:"), 10); if (!n) return;
      update(uid, (u,i) => { u[i] = { xp: (u[i]?.xp||0) + n }; });
    });
    $$("#mtb [data-take]").forEach(b => b.onclick = () => {
      const uid = b.closest("tr").dataset.uid;
      const n = parseInt(prompt("XP to take:"), 10); if (!n) return;
      update(uid, (u,i) => { u[i] = { xp: Math.max(0, (u[i]?.xp||0) - n) }; });
    });
    $$("#mtb [data-set]").forEach(b => b.onclick = () => {
      const uid = b.closest("tr").dataset.uid;
      const n = parseInt(prompt("New XP:"), 10); if (n == null || isNaN(n)) return;
      update(uid, (u,i) => { u[i] = { xp: Math.max(0, n) }; });
    });
    $$("#mtb [data-reset]").forEach(b => b.onclick = () => {
      const uid = b.closest("tr").dataset.uid;
      if (!confirm("Reset this member's XP?")) return;
      update(uid, (u,i) => { delete u[i]; });
    });
    $("#resetall").onclick = async () => {
      if (prompt("Type confirm:") !== "confirm") return;
      const c = await api(`/api/guilds/${S.gid}/levels`);
      c.users = {};
      await api(`/api/guilds/${S.gid}/levels`, {method:"PUT", body:JSON.stringify(c)});
      route();
    };
  }
}

if ($("#server-picker") && $("#content")) {
  loadServers().catch(console.error);

  window.addEventListener("hashchange", () => {
    try {
      route();
    } catch (error) {
      console.error("Route error:", error);
    }
  });

  try {
    route();
  } catch (error) {
    console.error("Startup route error:", error);
  }
}