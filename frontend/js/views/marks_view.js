window.MarksView = {
  props: ["rows", "mtm", "instruments", "user"],
  emits: ["refresh"],
  data() {
    return {
      form: { instrument_id: "", mark: "", index_price: "" },
      err: "",
      markLogs: [],
    };
  },
  computed: {
    frozenIds() {
      return new Set(this.rows.filter((r) => r.status === "frozen").map((r) => r.instrument_id));
    },
    selectedFrozen() {
      return this.form.instrument_id !== "" && this.frozenIds.has(Number(this.form.instrument_id));
    },
  },
  mounted() {
    this.loadLogs();
  },
  methods: {
    isFrozen(id) {
      return this.frozenIds.has(Number(id));
    },
    async loadLogs() {
      try {
        this.markLogs = await BasisAPI.audit("?entity=mark&limit=20");
      } catch (e) {
        this.markLogs = [];
      }
    },
    async save() {
      this.err = "";
      if (this.selectedFrozen) {
        this.err = "该标的标记价已 frozen：冻结期禁止改 mark/index（MK-FROZEN-WRITE），请先解冻";
        return;
      }
      try {
        await BasisAPI.upsertMark({
          instrument_id: Number(this.form.instrument_id),
          mark: Number(this.form.mark),
          index_price: Number(this.form.index_price),
        });
        this.form.mark = "";
        this.form.index_price = "";
        await this.loadLogs();
        this.$emit("refresh");
      } catch (e) { this.err = e.message; }
    },
    async freeze(id) {
      this.err = "";
      try {
        await BasisAPI.freezeMark(id);
        await this.loadLogs();
        this.$emit("refresh");
      } catch (e) { this.err = e.message; }
    },
    async unfreeze(id) {
      this.err = "";
      try {
        await BasisAPI.unfreezeMark(id);
        await this.loadLogs();
        this.$emit("refresh");
      } catch (e) { this.err = e.message; }
    },
    isAdmin() {
      return this.user && this.user.role === "admin";
    },
  },
  template: `
  <div>
    <div class="panel">
      <h3>更新标记价</h3>
      <div class="form-grid">
        <div><label>标的</label>
          <select v-model="form.instrument_id"><option value="">选择</option>
            <option v-for="i in instruments" :value="i.id">{{ i.symbol }}</option></select></div>
        <div><label>标记价</label><input v-model="form.mark" :disabled="selectedFrozen" /></div>
        <div><label>指数价</label><input v-model="form.index_price" :disabled="selectedFrozen" /></div>
      </div>
      <div class="row">
        <button class="btn" :disabled="selectedFrozen" @click="save">写入</button>
        <span class="tag bad" v-if="selectedFrozen">frozen 冻结簿 · 拒写 MK-FROZEN-WRITE</span>
      </div>
      <div class="err" v-if="err">{{ err }}</div>
    </div>
    <div class="panel">
      <h3>标记价盯市（正式标记册 mark_prices，账实同源）</h3>
      <table>
        <thead><tr><th>标的</th><th>标记</th><th>指数</th><th>基差(bps)</th><th>状态</th><th>冻结/解冻</th></tr></thead>
        <tbody>
          <tr v-for="r in rows" :key="r.instrument_id" :class="{ 'row-frozen': r.status==='frozen' }">
            <td>{{ r.symbol || r.instrument_id }}</td><td>{{ r.mark }}</td><td>{{ r.index_price }}</td>
            <td>{{ r.basis_bps }}</td>
            <td><span class="tag" :class="r.status==='frozen'?'bad':'ok'">{{ r.status }}</span></td>
            <td>
              <button class="btn danger" v-if="r.status!=='frozen' && isAdmin()" @click="freeze(r.instrument_id)">冻结</button>
              <button class="btn secondary" v-if="r.status==='frozen' && isAdmin()" @click="unfreeze(r.instrument_id)">解冻</button>
              <span class="meta" v-else-if="r.status==='frozen'">仅管理员可解冻</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel">
      <h3>盯市未实现（仅取正式标记，拒写影子价不上屏）</h3>
      <table>
        <thead><tr><th>簿</th><th>标的</th><th>仓位</th><th>均价</th><th>标记</th><th>标记口径</th><th>UPNL</th></tr></thead>
        <tbody>
          <tr v-for="(r,i) in mtm" :key="i">
            <td>{{ r.sleeve_id }}</td><td>{{ r.instrument_id }}</td><td>{{ r.qty }}</td>
            <td>{{ r.avg_entry }}</td><td>{{ r.mark }}</td>
            <td><span class="tag" :class="r.mark_status==='frozen'?'bad':'ok'">{{ r.mark_status }}</span></td>
            <td>{{ r.upnl }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel">
      <h3>标记冻结改价审计（拒写/争用/冻结/解冻）</h3>
      <table>
        <thead><tr><th>操作人</th><th>动作</th><th>标的</th><th>明细（含冻结簿号/拒写码）</th></tr></thead>
        <tbody>
          <tr v-for="l in markLogs" :key="l.id">
            <td>{{ l.actor }}</td>
            <td><span class="tag" :class="l.action==='reject_frozen'||l.action==='lock_contend'?'bad':''">{{ l.action }}</span></td>
            <td>{{ l.entity_id }}</td><td class="meta">{{ l.detail }}</td>
          </tr>
          <tr v-if="!markLogs.length"><td colspan="4" class="meta">暂无标记审计</td></tr>
        </tbody>
      </table>
    </div>
  </div>`
};
