window.HistoryView = {
  props: ["events"],
  template: `
  <div class="panel">
    <h3>业务时间线</h3>
    <table>
      <thead><tr><th>类型</th><th>编码</th><th>状态</th><th>明细</th><th>时间</th></tr></thead>
      <tbody>
        <tr v-for="(r,i) in events" :key="i"
            :class="{ 'row-frozen': r.kind==='mark_event' && (r.status==='reject_frozen' || r.status==='lock_contend') }">
          <td>{{ r.kind }}</td><td>{{ r.code }}</td>
          <td><span class="tag" :class="r.kind==='mark_event' && (r.status==='reject_frozen'||r.status==='lock_contend') ? 'bad' : ''">{{ r.status }}</span></td>
          <td class="meta">{{ r.detail || "" }}</td>
          <td>{{ r.created_at }}</td>
        </tr>
      </tbody>
    </table>
  </div>`
};
