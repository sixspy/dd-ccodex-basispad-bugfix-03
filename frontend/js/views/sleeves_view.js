window.SleevesView = {
  props: ["rows", "states"],
  emits: ["refresh"],
  methods: {
    marginStatus(id) {
      const m = (this.states || []).find((x) => x.sleeve_id === id);
      return m ? m.status : "-";
    },
    tagClass(status) {
      if (status === "ok") return "ok";
      if (status === "warn" || status === "call") return "warn";
      if (status === "liquidating" || status === "liquidated") return "bad";
      return "";
    }
  },
  template: `
  <div class="panel">
    <h3>策略纸面簿</h3>
    <table>
      <thead><tr><th>编码</th><th>名称</th><th>负责人</th><th>权益</th><th>敞口上限</th><th>状态</th><th>保证金态</th><th>强平回写积压</th></tr></thead>
      <tbody>
        <tr v-for="r in rows" :key="r.id">
          <td>{{ r.code }}</td><td>{{ r.title }}</td><td>{{ r.owner }}</td>
          <td>{{ r.base_equity }}</td><td>{{ r.max_gross_exposure }}</td>
          <td><span class="tag" :class="r.status==='active'?'ok':(r.status==='frozen'?'warn':'')">{{ r.status }}</span></td>
          <td><span class="tag" :class="tagClass(marginStatus(r.id))">{{ marginStatus(r.id) }}</span></td>
          <td>
            <span v-if="r.liq_writeback_stale_count > 0" class="tag bad">{{ r.liq_writeback_stale_count }} 笔未回写</span>
            <span v-else class="tag ok">无积压</span>
          </td>
        </tr>
      </tbody>
    </table>
    <p class="meta">回写积压 = 强平单已 executed 但保证金仍停 liquidating；交班须带清强平单号与占用旧值，禁止假绿。</p>
  </div>`
};
