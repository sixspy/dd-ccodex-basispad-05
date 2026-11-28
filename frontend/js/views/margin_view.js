window.MarginView = {
  props: ["states", "liqs", "sleeves", "marks"],
  emits: ["refresh"],
  data() {
    return {
      form: { sleeve_id: "", instrument_id: "1", qty: "" },
      err: "",
      lastEvidence: [],
      lastFrozen: [],
    };
  },
  computed: {
    frozenInstrumentIds() {
      return new Set((this.marks || []).filter((m) => m.status === "frozen").map((m) => m.instrument_id));
    },
  },
  methods: {
    isFrozen(id) {
      return this.frozenInstrumentIds.has(Number(id));
    },
    async recompute(id) {
      this.err = "";
      try {
        const out = await BasisAPI.recomputeMargin(id);
        this.lastEvidence = out.mark_evidence || [];
        this.lastFrozen = out.frozen_instruments || [];
        this.$emit("refresh");
      } catch (e) { this.err = e.message; }
    },
    async enqueue() {
      this.err = "";
      try {
        const out = await BasisAPI.enqueueLiq({
          sleeve_id: Number(this.form.sleeve_id),
          instrument_id: Number(this.form.instrument_id),
          qty: this.form.qty === "" ? null : Number(this.form.qty),
        });
        if (out && out.mark_status === "frozen") {
          this.err = "已按正式冻结标记入队（拒写价不参与强平触发）: " + out.trigger_mark;
        }
        this.$emit("refresh");
      } catch (e) { this.err = e.message; }
    },
    async execute(id) {
      try { await BasisAPI.executeLiq(id); this.$emit("refresh"); }
      catch (e) { this.err = e.message; }
    },
  },
  template: `
  <div>
    <div class="panel">
      <h3>保证金状态（占用与冻结改价联查，账实同源 official_mark_prices）</h3>
      <div class="meta" v-if="lastFrozen.length">
        最近重算涉及冻结标的：<span class="tag bad">{{ lastFrozen.join(", ") }}</span> 冻结期正式标记零改，占用不被拒写价污染
      </div>
      <table>
        <thead><tr><th>簿</th><th>权益</th><th>占用</th><th>可用</th><th>状态</th><th></th></tr></thead>
        <tbody>
          <tr v-for="r in states" :key="r.sleeve_id">
            <td>{{ r.sleeve_id }}</td><td>{{ r.equity }}</td><td>{{ r.used_margin }}</td>
            <td>{{ r.available }}</td>
            <td><span class="tag" :class="r.status==='ok'?'ok':(r.status==='warn'?'warn':'bad')">{{ r.status }}</span></td>
            <td><button class="btn secondary" @click="recompute(r.sleeve_id)">重算</button></td>
          </tr>
        </tbody>
      </table>
      <table v-if="lastEvidence.length">
        <thead><tr><th>标的</th><th>取数标记</th><th>标记状态</th><th>取数源</th></tr></thead>
        <tbody>
          <tr v-for="e in lastEvidence" :key="e.instrument_id" :class="{ 'row-frozen': e.mark_status==='frozen' }">
            <td>{{ e.instrument_id }}</td><td>{{ e.mark }}</td>
            <td><span class="tag" :class="e.mark_status==='frozen'?'bad':'ok'">{{ e.mark_status }}</span></td>
            <td class="meta">{{ e.mark_source }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel">
      <h3>入队强平</h3>
      <div class="form-grid">
        <div><label>策略簿</label>
          <select v-model="form.sleeve_id"><option value="">选择</option>
            <option v-for="s in sleeves" :value="s.id">{{ s.code }}</option></select></div>
        <div><label>标的ID</label><input v-model="form.instrument_id" /></div>
        <div><label>数量(可空=全平)</label><input v-model="form.qty" /></div>
      </div>
      <div class="row">
        <button class="btn danger" @click="enqueue">入队</button>
        <span class="tag bad" v-if="isFrozen(form.instrument_id)">该标的标记 frozen，触发价取正式冻结标记</span>
      </div>
      <div class="err" v-if="err">{{ err }}</div>
    </div>
    <div class="panel">
      <h3>强平队列</h3>
      <table>
        <thead><tr><th>编码</th><th>簿</th><th>标的</th><th>数量</th><th>触发标记</th><th>状态</th><th></th></tr></thead>
        <tbody>
          <tr v-for="r in liqs" :key="r.id" :class="{ 'row-frozen': isFrozen(r.instrument_id) }">
            <td>{{ r.code }}</td><td>{{ r.sleeve_id }}</td><td>{{ r.instrument_id }}</td>
            <td>{{ r.qty }}</td><td>{{ r.trigger_mark }}</td><td>{{ r.status }}</td>
            <td><button class="btn" v-if="r.status==='queued'" @click="execute(r.id)">执行强平</button></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>`
};
