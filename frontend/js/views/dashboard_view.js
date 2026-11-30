window.DashboardView = {
  props: ["summary"],
  template: `
  <div>
    <div class="panel">
      <div class="grid">
        <div class="kpi" v-for="k in cards" :key="k.label" :class="{ 'kpi-bad': k.bad }">
          <div class="label">{{ k.label }}</div>
          <div class="value" :class="{ 'val-bad': k.bad }">{{ k.value }}</div>
        </div>
      </div>
    </div>
    <div class="panel" v-if="stale.count > 0">
      <h3 class="val-bad">强平回写积压（已执行但保证金仍 liquidating）</h3>
      <table>
        <thead><tr><th>强平单</th><th>簿</th><th>标的</th><th>执行时刻</th><th>占用旧值</th></tr></thead>
        <tbody>
          <tr v-for="x in stale.items" :key="x.liq_id">
            <td>{{ x.liq_code }}</td><td>{{ x.sleeve_id }}</td><td>{{ x.instrument_id }}</td>
            <td>{{ x.executed_at }}</td><td>{{ x.occupied_old }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel">
      <h3>产品骨架</h3>
      <p class="meta">量化纸面台按永续标的与策略簿下单撮合，资金费率与标记价同源入账，结算封批与强平队列互锁。</p>
    </div>
  </div>`,
  computed: {
    stale() {
      return (this.summary && this.summary.liq_writeback_stale) || { count: 0, items: [] };
    },
    cards() {
      const s = this.summary || {};
      const staleCount = (s.liq_writeback_stale && s.liq_writeback_stale.count) || 0;
      return [
        { label: "活跃标的", value: s.instruments ?? "-" },
        { label: "活跃策略簿", value: s.active_sleeves ?? "-" },
        { label: "未完成委托", value: s.open_tickets ?? "-" },
        { label: "成交笔数", value: s.fills ?? "-" },
        { label: "强平排队", value: s.queued_liquidations ?? "-" },
        { label: "已执行强平", value: s.executed_liquidations ?? "-" },
        { label: "强平回写积压", value: staleCount, bad: staleCount > 0 },
        { label: "草稿费率", value: s.draft_funding ?? "-" },
        { label: "锁定结算", value: s.locked_settle_batches ?? "-" },
        { label: "官方结算", value: s.official_settle_batches ?? "-" },
        { label: "钱包余额合计", value: (s.wallet_balance_sum ?? 0).toFixed?.(2) ?? s.wallet_balance_sum },
        { label: "合计未实现盈亏", value: (s.aggregate_upnl ?? 0).toFixed?.(2) ?? s.aggregate_upnl },
      ];
    }
  }
};
