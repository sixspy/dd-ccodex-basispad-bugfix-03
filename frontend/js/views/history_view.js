window.HistoryView = {
  props: ["events"],
  methods: {
    wbText(r) {
      if (r.kind !== "liq") return "";
      if (r.writeback_state === "stale") return "回写漏";
      if (r.writeback_state === "written") return "已回写";
      return "待执行";
    },
    wbClass(r) {
      if (r.kind !== "liq") return "";
      if (r.writeback_state === "stale") return "bad";
      if (r.writeback_state === "written") return "ok";
      return "warn";
    }
  },
  template: `
  <div class="panel">
    <h3>业务时间线</h3>
    <table>
      <thead><tr><th>类型</th><th>编码</th><th>状态</th><th>保证金回写</th><th>时间</th></tr></thead>
      <tbody>
        <tr v-for="(r,i) in events" :key="i">
          <td>{{ r.kind }}</td><td>{{ r.code }}</td><td>{{ r.status }}</td>
          <td><span v-if="r.kind==='liq'" class="tag" :class="wbClass(r)">{{ wbText(r) }}</span><span v-else class="meta">—</span></td>
          <td>{{ r.created_at }}</td>
        </tr>
      </tbody>
    </table>
    <p class="meta">已执行强平若保证金仍 liquidating，时间线标“回写漏”，不得当作已清算齐套。</p>
  </div>`
};
