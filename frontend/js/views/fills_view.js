window.FillsView = {
  props: ["rows"],
  methods: {
    liqBadge(r) {
      if (r.source !== "liquidation") return "";
      return r.note || "强平成交";
    }
  },
  template: `
  <div class="panel">
    <h3>成交回报</h3>
    <table>
      <thead><tr><th>编码</th><th>委托</th><th>簿</th><th>标的</th><th>方向</th><th>价格</th><th>数量</th><th>手续费</th><th>来源</th><th>强平回写联检</th></tr></thead>
      <tbody>
        <tr v-for="r in rows" :key="r.id">
          <td>{{ r.code }}</td><td>{{ r.ticket_id }}</td><td>{{ r.sleeve_id }}</td><td>{{ r.instrument_id }}</td>
          <td>{{ r.side }}</td><td>{{ r.price }}</td><td>{{ r.qty }}</td><td>{{ r.fee }}</td>
          <td><span class="tag" :class="r.source==='liquidation'?'warn':''">{{ r.source }}</span></td>
          <td>
            <span v-if="r.source==='liquidation'" class="tag ok">同事务回写 · {{ liqBadge(r) }}</span>
            <span v-else class="meta">—</span>
          </td>
        </tr>
      </tbody>
    </table>
    <p class="meta">强平成交与保证金回写同事务同源；回写缺失则整笔回滚，正式成交零增，不会出现无回写的强平成交。</p>
  </div>`
};
