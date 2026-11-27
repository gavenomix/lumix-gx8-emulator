/* gx8core - the hot part of the GX8 emulator's Stage 3 machine, in C.
 *
 * What is here is a line-by-line port of code in tools/emu/gx8smp.py (classes Gic and Core),
 * made because Python hooks cost microseconds each and about 270,000 of them fired per
 * pretend second. The Python code stays: it is the reference (Machine(core='py')), and
 * tools/emu/test_ccore.py runs both and wants identical machines. When behaviour has to
 * change, change the Python first, then this, and let the test say they agree.
 *
 * Stage 1 (2026-11-20): interrupt controller state and registers, the per-core code hooks
 * (wfi, scheduler wait loop, interrupt-open places, exception returns, idle delay), interrupt
 * entry, and one core's turn. Everything else (timers, serial ports, the other devices, the
 * round-robin loop) is still Python; register accesses outside the interrupt controller are
 * handed to Python through a callback.
 *
 * Stage 2 (2026-11-20): the timers (class Timers): channel registers, the clock, periodic
 * sources and the one-shot device delays. A one-shot event's callable stays in Python: here
 * it is (counts left, id), and when it is due Python is asked to call number id.
 *
 * One process can hold several machines (the comparison test runs two side by side, the
 * snapshot test builds one after another), so nothing here is a global: every machine has
 * its own gx_machine, which Python allocates (gx_machine_size bytes) and passes to every
 * call; a hook gets its core's gx_core_ctx, which points back at the machine.
 *
 * No Unicorn headers are needed: Python passes the four library functions as pointers.
 * Emulator only [EMU]; nothing here knows about a camera.
 */
#include <stdint.h>
#include <string.h>

#define EXPORT __declspec(dllexport)

#define NC 4
#define MAXPEND 96
#define MAXACT 16
#define MAXIRQ 1024
#define MAXMISS 200
#define MAXCHAN 32              /* 13 timer blocks x 2 channels = 26 can exist */
#define MAXPER 32
#define MAXEV 256
#define MAXTWRITES 200
#define GX_VERSION 3

enum { ST_RUN = 0, ST_SLEEP = 1, ST_SPIN = 2, ST_PARKED = 3, ST_DEAD = 4 };
enum { WHY_NONE = 0, WHY_SCHED = 1, WHY_WFI = 2, WHY_PARKED = 3, WHY_EMU_ERROR = 4,
       WHY_RET_LANDED = 5, WHY_IRQ_LANDED = 6, WHY_STORM = 7, WHY_PYTHON = 8 };
/* gx_state.limit: a fixed-size table here was too small for what the machine did. The
 * Python lists have no such limits, so from that moment the two cores may differ; the
 * Python side raises an error as soon as it sees a bit (gx8ccore.Ccore.check). */
enum { LIM_PENDING = 1, LIM_ACTIVE = 2, LIM_IRQ_ID = 4, LIM_PAGE = 8, LIM_CHAN = 16, LIM_EVENTS = 32,
       LIM_PERIODIC = 64 };
enum { IN_C_GIC = 1, IN_C_TIMERS = 2 };         /* gx_config.in_c: which devices are answered here */

/* ---- the state: plain data only, saved and loaded as one block (snapshot.py) ---- */
typedef struct {
    uint32_t state, why, why_a, why_b;
    uint32_t wfi, wfi_set, irq_at, irq_at_set, ret_at, ret_at_set, pass, pad;
    uint64_t insns, irqs_taken;
} gx_core_state;

typedef struct {
    uint32_t enabled[MAXIRQ / 32];              /* shared interrupt ids (>= 32) */
    uint32_t enabled_local[NC];                 /* ids < 32, per core */
    uint32_t npend[NC];
    uint32_t pend_irq[NC][MAXPEND];             /* in the order they became pending */
    uint32_t pend_src[NC][MAXPEND];
    uint32_t nactive[NC];
    uint32_t active[NC][MAXACT];
    uint32_t acks[NC][MAXIRQ];
    uint32_t log_count, pad;
} gx_gic_state;

/* Timers in gx8smp.py. A channel there is [load, value, control]; value is a Python int that
 * may pass below 0 for a moment, hence 64 bits and signed. */
typedef struct { uint32_t addr, load, control, ended; int64_t value; uint64_t reads; } gx_chan;   /* ended: Timers.ch[..][3] */
typedef struct { uint32_t irq, pad; int64_t period, left; } gx_periodic;
typedef struct { int64_t counts; uint32_t id, pad; } gx_event;

typedef struct {
    uint64_t clock;
    uint32_t nchan, nperiodic, nevents, nwrites;
    gx_chan chan[MAXCHAN];                      /* in the order they were first touched */
    gx_periodic periodic[MAXPER];               /* in the order they were added */
    gx_event events[MAXEV];                     /* in the order they were added */
    uint32_t writes[MAXTWRITES][2];             /* (address, value) of the first 200 register writes */
    uint64_t fired[MAXIRQ];                     /* irq -> times raised by a timer */
} gx_timer_state;

typedef struct {
    uint32_t version, size, ncores, nmissed;
    uint32_t limit, pad;
    uint32_t missed[MAXMISS][3];                /* turn, core, pc */
    gx_core_state core[NC];
    gx_gic_state gic;
    gx_timer_state timers;
} gx_state;

/* ---- everything that is a pointer or a setting: rebuilt on every start ---- */
typedef struct uc_struct uc_engine;
typedef int (*fn_emu_start)(uc_engine *, uint64_t, uint64_t, uint64_t, size_t);
typedef int (*fn_emu_stop)(uc_engine *);
typedef int (*fn_reg_read)(uc_engine *, int, void *);
typedef int (*fn_reg_write)(uc_engine *, int, const void *);
typedef void (*fn_py_hw)(int core, int is_write, uint64_t addr, int size, int64_t value);
typedef void (*fn_py_event)(uint32_t id);       /* a one-shot timer event is due: call it */
typedef int (*fn_py_page)(int core, uint64_t vaddr, int type);  /* first touch of a page: map it; 0 = cannot */

typedef struct { int64_t left; void *stop; } gx_budget;      /* gx8smp.Budget */

typedef struct gx_machine gx_machine;

typedef struct {
    int n, pad;
    uc_engine *uc;
    gx_budget *budget;
    gx_machine *m;
    gx_gic_state *gic;          /* = &m->S->gic: the block hook wants it at hand */
    uint32_t skip_write, skip_write_set;        /* Core._skip_write (callback regions) */
} gx_core_ctx;

/* One register page of one core as a callback region (gx8smp.HW_MODE 'mmio'). Python
 * allocates one per (core, page), keeps it alive and gives it to uc_mmio_map as user data. */
typedef struct { gx_core_ctx *c; uint8_t *buf; uint32_t page, pad; } gx_region;

typedef struct {
    fn_emu_start emu_start; fn_emu_stop emu_stop; fn_reg_read reg_read; fn_reg_write reg_write;
    fn_py_hw py_hw; fn_py_event py_event; fn_py_page py_page;
    int32_t reg_cpsr, reg_spsr, reg_lr, reg_pc, reg_r0;
    uint32_t irq_vector, sched_next, ram_size, bytes_per_insn;
    uint32_t gic_base, gic_end;
    uint32_t timer_base, timer_end, timer_irq_table;
    uint32_t in_c;          /* IN_C_* bits; 0: every register access goes to Python (exploring, statistics) */
    uint32_t wrong;         /* test_ccore.py --wrong: bit 0 = acknowledge the LAST enabled id;
                               test_hw_mmio.py --wrong: bit 1 = a callback region does not store;
                               test_tlb_mode.py --wrong-it: bit 2 = the TLB fill leaves the IT state */
} gx_config;

#define MAXRANGES 64
#define MAXSPECIAL 256
#define PAGEMAP 4096

struct gx_machine {
    gx_state *S;
    uint8_t *ram;
    gx_config C;
    gx_core_ctx core[NC];
    uint32_t range_lo[MAXRANGES], range_hi[MAXRANGES];      /* device ranges Python answers */
    int nranges;
    uint32_t special[MAXSPECIAL];                           /* single addresses Python answers */
    int nspecial;
    uint32_t page_key[PAGEMAP];                 /* open addressing; key = page | 1 */
    uint8_t *page_ptr[PAGEMAP];
    uint32_t cur_turn;
    int py_error;                               /* a Python callback failed: stop, Python raises */
    uint64_t starts;                            /* engine starts: a statistic, not machine state */
    uint64_t fills;                             /* fills of the virtual TLB: a statistic */
    uint8_t mapped[NC][0x20000];                /* one bit per 4 KB page: mapped on this core (Core._pages) */
};

/* ---- small helpers ---- */
static uint32_t ram32(gx_machine *m, uint32_t a) { uint32_t v; memcpy(&v, m->ram + a, 4); return v; }
static uint32_t rreg(gx_core_ctx *c, int id) { uint32_t v = 0; c->m->C.reg_read(c->uc, id, &v); return v; }
static void wreg(gx_core_ctx *c, int id, uint32_t v) { c->m->C.reg_write(c->uc, id, &v); }

static uint8_t *page_of(gx_machine *m, uint32_t page) {
    uint32_t h = (page >> 12) * 2654435761u % PAGEMAP;
    for (int i = 0; i < PAGEMAP; i++) {
        uint32_t k = m->page_key[(h + i) % PAGEMAP];
        if (k == (page | 1)) return m->page_ptr[(h + i) % PAGEMAP];
        if (k == 0) return 0;
    }
    return 0;
}

/* Python tells us where the buffer of a hardware page is (Machine.hw_page makes them). */
EXPORT int gx_set_page(gx_machine *m, uint32_t page, uint8_t *ptr) {
    uint32_t h = (page >> 12) * 2654435761u % PAGEMAP;
    for (int i = 0; i < PAGEMAP - 1; i++) {     /* one slot always stays empty: look-ups end */
        uint32_t j = (h + i) % PAGEMAP;
        if (m->page_key[j] == 0 || m->page_key[j] == (page | 1)) { m->page_key[j] = page | 1; m->page_ptr[j] = ptr; return 1; }
    }
    return 0;
}

/* a register read's value goes straight into our page buffer, as in Core._on_hw_read */
static void put_value(gx_machine *m, uint32_t addr, int size, uint32_t v) {
    uint8_t *p = page_of(m, addr & ~0xFFFu);
    if (!p) { m->S->limit |= LIM_PAGE; return; }
    memcpy(p + (addr & 0xFFF), &v, size > 4 ? 4 : size);
}

/* ---- interrupt controller: Gic in gx8smp.py ---- */
static int is_enabled(gx_gic_state *g, int core, uint32_t irq) {
    if (irq < 32) return (g->enabled_local[core] >> irq) & 1;
    return irq < MAXIRQ ? (g->enabled[irq / 32] >> (irq % 32)) & 1 : 0;
}

static void raise_one(gx_state *S, int c, uint32_t irq, uint32_t source) {   /* pending[c].setdefault(irq, source) */
    gx_gic_state *g = &S->gic;
    uint32_t n = g->npend[c];
    for (uint32_t i = 0; i < n; i++) if (g->pend_irq[c][i] == irq) return;   /* keeps its place */
    if (irq >= MAXIRQ) S->limit |= LIM_IRQ_ID;
    if (n < MAXPEND) { g->pend_irq[c][n] = irq; g->pend_src[c][n] = source; g->npend[c] = n + 1; }
    else S->limit |= LIM_PENDING;
}

EXPORT void gx_raise_irq(gx_machine *m, uint32_t irq, int core, uint32_t source) {  /* core < 0: every core */
    if (core >= 0) raise_one(m->S, core, irq, source);
    else for (int c = 0; c < NC; c++) raise_one(m->S, c, irq, source);
}

static void pend_remove(gx_gic_state *g, int c, uint32_t irq) {     /* pending[c].pop(irq, None) */
    uint32_t n = g->npend[c];
    for (uint32_t i = 0; i < n; i++) if (g->pend_irq[c][i] == irq) {
        for (uint32_t j = i + 1; j < n; j++) { g->pend_irq[c][j - 1] = g->pend_irq[c][j]; g->pend_src[c][j - 1] = g->pend_src[c][j]; }
        g->npend[c] = n - 1;
        return;
    }
}

EXPORT void gx_pend_remove(gx_machine *m, int core, uint32_t irq) { pend_remove(&m->S->gic, core, irq); }

static int deliverable(gx_gic_state *g, int core) {
    if (g->nactive[core]) return 0;
    for (uint32_t i = 0; i < g->npend[core]; i++) if (is_enabled(g, core, g->pend_irq[core][i])) return 1;
    return 0;
}

EXPORT int gx_deliverable(gx_machine *m, int core) { return deliverable(&m->S->gic, core); }

/* 1 = this register is the controller's and *v is its value; 0 = "None" in the Python */
static int gic_read(gx_machine *m, uint32_t addr, uint32_t *v) {
    gx_gic_state *g = &m->S->gic;
    uint32_t rel = addr - m->C.gic_base;
    int core = (rel >> 15) & 3;
    uint32_t off = rel & 0x7FFF;
    if (off == 0x200C) {                                            /* acknowledge */
        int pick = -1;
        for (uint32_t i = 0; i < g->npend[core]; i++)
            if (is_enabled(g, core, g->pend_irq[core][i])) {        /* the first enabled one, in order */
                pick = (int)i;
                if (!(m->C.wrong & 1)) break;
            }
        if (pick >= 0) {
            uint32_t irq = g->pend_irq[core][pick], src = g->pend_src[core][pick];
            pend_remove(g, core, irq);
            if (g->nactive[core] < MAXACT) g->active[core][g->nactive[core]++] = irq;
            else m->S->limit |= LIM_ACTIVE;
            g->log_count++;
            if (irq < MAXIRQ) g->acks[core][irq]++;
            *v = irq | (irq < 16 ? src << 10 : 0);
            return 1;
        }
        *v = 0x3FF;                                                 /* spurious */
        return 1;
    }
    if (off >= 0x1100 && off < 0x1200) {                            /* enable bits read back */
        uint32_t base = ((off & 0x7F) / 4) * 32, out = 0;
        for (int i = 0; i < 32; i++) if (is_enabled(g, core, base + i)) out |= 1u << i;
        *v = out;
        return 1;
    }
    return 0;
}

static void gic_write(gx_machine *m, uint32_t addr, uint32_t value) {
    gx_state *S = m->S;
    gx_gic_state *g = &S->gic;
    uint32_t rel = addr - m->C.gic_base;
    int core = (rel >> 15) & 3;
    uint32_t off = rel & 0x7FFF;
    if (off == 0x2010) {                                            /* end of interrupt */
        uint32_t irq = value & 0x3FF, n = g->nactive[core];
        for (uint32_t i = 0; i < n; i++) if (g->active[core][i] == irq) {    /* list.remove: the first */
            for (uint32_t j = i + 1; j < n; j++) g->active[core][j - 1] = g->active[core][j];
            g->nactive[core] = n - 1;
            break;
        }
        g->log_count++;
    } else if (off == 0x1F00) {                                     /* software interrupt */
        uint32_t irq = value & 0xF, targets = (value >> 16) & 0xFF, mode = (value >> 24) & 3;
        for (int c = 0; c < NC; c++) {
            int hit = mode == 1 ? c != core : mode == 2 ? c == core : (int)((targets >> c) & 1);
            if (hit && (uint32_t)c < S->ncores) raise_one(S, c, irq, (uint32_t)core);
        }
        g->log_count++;
    }
    if (off >= 0x1100 && off < 0x1200) {                            /* set / clear enable */
        uint32_t base = ((off & 0x7F) / 4) * 32;
        int on = off < 0x1180;
        for (int i = 0; i < 32; i++) if ((value >> i) & 1) {
            uint32_t irq = base + i;
            if (irq < 32) { if (on) g->enabled_local[core] |= 1u << irq; else g->enabled_local[core] &= ~(1u << irq); }
            else { if (on) g->enabled[irq / 32] |= 1u << (irq % 32); else g->enabled[irq / 32] &= ~(1u << (irq % 32)); }
            g->log_count++;
        }
    } else if (off >= 0x1200 && off < 0x1280) {                     /* set pending */
        uint32_t base = ((off & 0x7F) / 4) * 32;
        for (int i = 0; i < 32; i++) if ((value >> i) & 1) gx_raise_irq(m, base + i, base + i < 32 ? core : -1, 0);
    } else if (off >= 0x1280 && off < 0x1300) {                     /* clear pending */
        uint32_t base = ((off & 0x7F) / 4) * 32;
        for (int i = 0; i < 32; i++) if ((value >> i) & 1) {
            if (base + i < 32) pend_remove(g, core, base + i);
            else for (int c = 0; c < NC; c++) pend_remove(g, c, base + i);
        }
    }
}

/* for the Python stand-in of class Gic (CGic.read / write) */
EXPORT int gx_gic_read(gx_machine *m, uint32_t addr, uint32_t *v) { return gic_read(m, addr, v); }
EXPORT void gx_gic_write(gx_machine *m, uint32_t addr, uint32_t value) { gic_write(m, addr, value); }

/* ---- timers: Timers in gx8smp.py ---- */
static gx_chan *chan_of(gx_machine *m, uint32_t addr) {             /* Timers._ch: ch.setdefault(addr & ~0x1F) */
    gx_timer_state *t = &m->S->timers;
    uint32_t key = addr & ~0x1Fu;
    for (uint32_t i = 0; i < t->nchan; i++) if (t->chan[i].addr == key) return &t->chan[i];
    if (t->nchan >= MAXCHAN) { m->S->limit |= LIM_CHAN; return &t->chan[MAXCHAN - 1]; }
    gx_chan *c = &t->chan[t->nchan++];
    memset(c, 0, sizeof *c);
    c->addr = key;
    return c;
}

static int gx_reload_restarts = 1;                                  /* gx8smp.RELOAD_RESTARTS */
EXPORT void gx_set_timer_reload(int on) { gx_reload_restarts = on; }
static int gx_park_wakes = 1;                                       /* gx8smp.PARK_WAKES */
EXPORT void gx_set_park_wake(int on) { gx_park_wakes = on; }

static int timer_read(gx_machine *m, uint32_t addr, uint32_t *v) {  /* 0 = "None" in the Python */
    uint32_t off = addr & 0x1F;
    if ((addr & 0xFC0) || (off != 0 && off != 4 && off != 8)) return 0;
    gx_chan *c = chan_of(m, addr);
    if (off == 4) {
        c->reads++;
        if (c->load || c->control) *v = (uint32_t)c->value;         /* set up by the firmware */
        else *v = (uint32_t)(0 - (m->S->timers.clock + c->reads));  /* free-running, counts down */
        return 1;
    }
    *v = off == 0 ? c->load : c->control;
    return 1;
}

static void timer_write(gx_machine *m, uint32_t addr, uint32_t value) {
    gx_timer_state *t = &m->S->timers;
    if (t->nwrites < MAXTWRITES) { t->writes[t->nwrites][0] = addr; t->writes[t->nwrites][1] = value; t->nwrites++; }
    uint32_t off = addr & 0x1F;
    if ((addr & 0xFC0) || (off != 0 && off != 8)) return;
    gx_chan *c = chan_of(m, addr);
    if (off == 0) {
        c->load = value; c->value = value;
        /* Timers.write, RELOAD_RESTARTS (2026-11-25): an ended mode-2 one-shot with its
         * interrupt on is started again by a write to its load register. NARROWED 2026-11-26:
         * only one that ran out by itself (ended; see the Python for the manual's words). */
        if (gx_reload_restarts && c->ended && (c->control & 0xA3) == 0x23) { c->control |= 0x80; c->ended = 0; }
    }
    else {
        if ((value & 0x80) && !(c->control & 0x80)) c->value = c->load;
        c->control = value;
        c->ended = 0;
    }
}

EXPORT int gx_timer_read(gx_machine *m, uint32_t addr, uint32_t *v) { return timer_read(m, addr, v); }
EXPORT void gx_timer_write(gx_machine *m, uint32_t addr, uint32_t value) { timer_write(m, addr, value); }

static void timer_fire(gx_machine *m, uint32_t irq) {               /* fired[irq] += 1; gic.raise_irq(irq, 0) */
    if (irq < MAXIRQ) m->S->timers.fired[irq]++;
    else m->S->limit |= LIM_IRQ_ID;
    raise_one(m->S, 0, irq, 0);         /* shared line -> core 0 [INF: no target set-up seen] */
}

EXPORT int gx_timer_after(gx_machine *m, int64_t counts, uint32_t id) {     /* Timers.after */
    gx_timer_state *t = &m->S->timers;
    if (t->nevents >= MAXEV) return 0;
    t->events[t->nevents].counts = counts; t->events[t->nevents].id = id; t->events[t->nevents].pad = 0;
    t->nevents++;
    return 1;
}

EXPORT int gx_timer_add_periodic(gx_machine *m, uint32_t irq, int64_t period) {     /* Timers.add_periodic */
    gx_timer_state *t = &m->S->timers;
    if (t->nperiodic >= MAXPER || period <= 0 || irq >= MAXIRQ) return 0;
    gx_periodic *p = &t->periodic[t->nperiodic++];
    p->irq = irq; p->pad = 0; p->period = period; p->left = period;
    return 1;
}

EXPORT int gx_timer_next(gx_machine *m, int64_t *out) {             /* Timers.next_expiry; 0 = None */
    gx_timer_state *t = &m->S->timers;
    int have = 0;
    int64_t best = 0;
#define CONSIDER(x) do { int64_t v_ = (x); if (!have || v_ < best) { best = v_; have = 1; } } while (0)
    for (uint32_t i = 0; i < t->nchan; i++) if ((t->chan[i].control & 0xA0) == 0xA0 && t->chan[i].load) CONSIDER(t->chan[i].value);
    for (uint32_t i = 0; i < t->nperiodic; i++) CONSIDER(t->periodic[i].left);
    for (uint32_t i = 0; i < t->nevents; i++) CONSIDER(t->events[i].counts);
#undef CONSIDER
    *out = best;
    return have;
}

/* Timers.advance. Order as there: the one-shot events first (all are counted down and the
 * due ones taken off the list BEFORE the first is called; a callback may raise interrupts,
 * add events - those wait for the next advance - or add a periodic source, which is counted
 * down below in this same advance), then the periodic sources, then the channels in the
 * order they were first touched. Returns 0 when a Python callback failed (Python raises). */
EXPORT int gx_timer_advance(gx_machine *m, int64_t counts) {
    gx_timer_state *t = &m->S->timers;
    m->py_error = 0;
    t->clock += (uint64_t)counts;
    if (t->nevents) {
        uint32_t due[MAXEV], ndue = 0, keep = 0;
        for (uint32_t i = 0; i < t->nevents; i++) {
            t->events[i].counts -= counts;
            if (t->events[i].counts <= 0) due[ndue++] = t->events[i].id;
            else t->events[keep++] = t->events[i];
        }
        t->nevents = keep;
        for (uint32_t i = 0; i < ndue; i++) {
            m->C.py_event(due[i]);
            if (m->py_error) return 0;
        }
    }
    for (uint32_t i = 0; i < t->nperiodic; i++) {
        gx_periodic *p = &t->periodic[i];
        p->left -= counts;
        while (p->left <= 0) { p->left += p->period; timer_fire(m, p->irq); }
    }
    for (uint32_t i = 0; i < t->nchan; i++) {
        gx_chan *c = &t->chan[i];
        if (!(c->control & 0x80) || !c->load) continue;
        c->value -= counts;
        while (c->value <= 0) {
            if (c->control & 0x20) {            /* interrupt number: 16-bit word in RAM, read when it fires */
                uint32_t idx = ((c->addr - m->C.timer_base) >> 12) * 2 + ((c->addr >> 5) & 1);
                uint16_t irq; memcpy(&irq, m->ram + m->C.timer_irq_table + 4 * idx, 2);
                timer_fire(m, irq);
            }
            if (c->control & 0x40) c->value += c->load;
            else { c->control &= ~0x80u; c->value = 0; c->ended = 1; break; }     /* one shot: stops, by itself */
        }
    }
    return 1;
}

/* ---- hardware register accesses: Core._on_hw_read / _on_hw_write ----
 * Which accesses may skip Python: only those where the Python code would do nothing to the
 * machine. That is (a) the interrupt controller, done here; (b) an address that is in no
 * device range and is no key of machine.pins / MMIO_READS: a plain register, whose page
 * already holds the last written value. Everything else goes to Python (py_hw), which runs
 * the unchanged Core._on_hw_read / _on_hw_write. Sending too much there is always safe. */
static int is_special(gx_machine *m, uint32_t addr) {
    for (int i = 0; i < m->nspecial; i++) if (m->special[i] == addr) return 1;
    return 0;
}

static int for_python(gx_machine *m, uint32_t addr) {
    for (int i = 0; i < m->nranges; i++) if (addr >= m->range_lo[i] && addr < m->range_hi[i]) return 1;
    return is_special(m, addr);
}

EXPORT void gx_hook_read(uc_engine *uc, int type, uint64_t address, int size, int64_t value, void *user) {
    gx_core_ctx *c = (gx_core_ctx *)user;
    gx_machine *m = c->m;
    uint32_t addr = (uint32_t)address;
    (void)uc; (void)type; (void)value;
    if ((m->C.in_c & IN_C_GIC) && addr >= m->C.gic_base && addr < m->C.gic_end) {
        uint32_t v;
        if (gic_read(m, addr, &v)) put_value(m, addr, size, v);
        else if (is_special(m, addr)) m->C.py_hw(c->n, 0, address, size, 0);   /* a pin on a controller address */
        return;
    }
    if ((m->C.in_c & IN_C_TIMERS) && addr >= m->C.timer_base && addr < m->C.timer_end) {
        uint32_t v;
        if (timer_read(m, addr, &v)) put_value(m, addr, size, v);
        else if (is_special(m, addr)) m->C.py_hw(c->n, 0, address, size, 0);
        return;
    }
    if (for_python(m, addr)) m->C.py_hw(c->n, 0, address, size, 0);
    /* else: a plain register - the page already holds what was last written */
}

EXPORT void gx_hook_write(uc_engine *uc, int type, uint64_t address, int size, int64_t value, void *user) {
    gx_core_ctx *c = (gx_core_ctx *)user;
    gx_machine *m = c->m;
    uint32_t addr = (uint32_t)address;
    (void)uc; (void)type;
    uint64_t mask = size >= 8 ? ~0ull : (1ull << (8 * size)) - 1;
    if ((m->C.in_c & IN_C_GIC) && addr >= m->C.gic_base && addr < m->C.gic_end) {
        gic_write(m, addr, (uint32_t)((uint64_t)value & mask));
        return;
    }
    if ((m->C.in_c & IN_C_TIMERS) && addr >= m->C.timer_base && addr < m->C.timer_end) {
        timer_write(m, addr, (uint32_t)((uint64_t)value & mask));
        return;
    }
    if (for_python(m, addr)) m->C.py_hw(c->n, 1, address, size, value);
}

/* ---- register pages as callback regions: Core._mmio_read / _mmio_write ----
 * What the two hooks above do, then the value from / into the page buffer: with the hooks,
 * Unicorn itself read or wrote that buffer right after the hook returned. offset is counted
 * from the start of the region (one page); Unicorn asks for 1, 2 or 4 bytes. */
EXPORT uint64_t gx_mmio_read(uc_engine *uc, uint64_t offset, unsigned size, void *user) {
    gx_region *r = (gx_region *)user;
    uint64_t v = 0;
    gx_hook_read(uc, 0, (uint64_t)r->page + offset, (int)size, 0, r->c);
    if (size > 8 || offset + size > 0x1000) return 0;
    memcpy(&v, r->buf + offset, size);
    return v;
}

EXPORT void gx_mmio_write(uc_engine *uc, uint64_t offset, unsigned size, uint64_t value, void *user) {
    gx_region *r = (gx_region *)user;
    gx_core_ctx *c = r->c;
    uint32_t addr = r->page + (uint32_t)offset;
    if (c->skip_write_set && c->skip_write == addr) c->skip_write_set = 0;     /* Core._on_unmapped has done this one */
    else gx_hook_write(uc, 0, addr, (int)size, (int64_t)value, c);
    if (size > 8 || offset + size > 0x1000 || (c->m->C.wrong & 2)) return;
    memcpy(r->buf + offset, &value, size);
}

EXPORT void gx_skip_write(gx_machine *m, int n, uint32_t addr) {
    m->core[n].skip_write = addr; m->core[n].skip_write_set = 1;
}

/* ---- the virtual TLB's fill: tlb_fill in gx8smp.py (see TLB_MODE there for the why) ----
 * Unicorn asks where an address is and what may be done there, on the first access to a page
 * and again when an access needs a right the page's entry does not have. Our answer: the
 * address is itself (the firmware never switches the MMU on); a fetch gets read + execute,
 * a load or store read + write. Never write + execute at once: only then does a store take
 * Unicorn's fast path [measured]. A store over translated code is still noticed [measured,
 * test_tlb_mode.py check 3; how Unicorn does it was not looked at].
 * Two more jobs: (1) before a load / store fill Unicorn has put the instruction's IT state
 * into the CPSR and never takes it out again [measured 2026-11-21, unicorn 2.1.4]: clear it
 * (while a block runs the IT bits in the CPSR are 0; the translated code keeps them);
 * (2) a load or store to a page outside RAM that this core has not mapped yet: Python maps
 * it (first touch of a register page), because nothing else catches an unmapped address in
 * this mode. Not for a fetch: Unicorn asks for the page of the run's end address at every
 * start, and reports a real jump into nowhere itself. */
typedef struct { uint64_t paddr; uint32_t perms; } gx_tlb_entry;    /* uc_tlb_entry */
#define GX_MEM_FETCH 18                         /* UC_MEM_FETCH */
#define CPSR_IT 0x0600FC00u

EXPORT void gx_page_mapped(gx_machine *m, int n, uint32_t page) {
    m->mapped[n][page >> 15] |= (uint8_t)(1u << ((page >> 12) & 7));
}

EXPORT uint64_t gx_fills(gx_machine *m) { return m->fills; }

EXPORT int gx_hook_tlb(uc_engine *uc, uint64_t vaddr, int type, gx_tlb_entry *e, void *user) {
    gx_core_ctx *c = (gx_core_ctx *)user;
    gx_machine *m = c->m;
    uint32_t a = (uint32_t)vaddr, top = a >> 28;
    (void)uc;
    m->fills++;
    if (type != GX_MEM_FETCH && !(m->C.wrong & 4)) {
        uint32_t cpsr = rreg(c, m->C.reg_cpsr);
        if (cpsr & CPSR_IT) wreg(c, m->C.reg_cpsr, cpsr & ~CPSR_IT);
    }
    if (type != GX_MEM_FETCH && !(top == 0 || top == 1 || top == 8 || top == 9)
        && !((m->mapped[c->n][a >> 15] >> ((a >> 12) & 7)) & 1)) {
        if (!m->C.py_page(c->n, vaddr, type)) return 0;
    }
    e->paddr = vaddr;
    e->perms = type == GX_MEM_FETCH ? 5 : 3;    /* read + execute : read + write */
    return 1;
}

/* ---- per-core code hooks ---- */
#define CPSR_I 0x80u
#define CPSR_T 0x20u

static int sched_idle(gx_machine *m, int n) {                       /* Core._sched_idle */
    uint32_t t = ram32(m, m->C.sched_next + 4 * n);
    return t == 0 || (t < m->C.ram_size - 0x100 && !(ram32(m, t + 0x98) & 0x8000));
}

EXPORT void gx_hook_wfi(uc_engine *uc, uint64_t addr, uint32_t size, void *user) {
    gx_core_ctx *c = (gx_core_ctx *)user;
    gx_core_state *s = &c->m->S->core[c->n];
    (void)uc; (void)size;
    if (rreg(c, c->m->C.reg_cpsr) & CPSR_T) { s->wfi = (uint32_t)addr; s->wfi_set = 1; }
}

EXPORT void gx_hook_sched(uc_engine *uc, uint64_t addr, uint32_t size, void *user) {
    gx_core_ctx *c = (gx_core_ctx *)user;
    gx_machine *m = c->m;
    (void)addr; (void)size;
    if (sched_idle(m, c->n) && !deliverable(&m->S->gic, c->n)) {
        m->S->core[c->n].state = ST_SPIN; m->S->core[c->n].why = WHY_SCHED;
        m->C.emu_stop(uc);
    }
}

EXPORT void gx_hook_open(uc_engine *uc, uint64_t addr, uint32_t size, void *user) {
    gx_core_ctx *c = (gx_core_ctx *)user;
    gx_machine *m = c->m;
    (void)size;
    if (m->S->gic.npend[c->n] && deliverable(&m->S->gic, c->n) && !(rreg(c, m->C.reg_cpsr) & CPSR_I)) {
        m->S->core[c->n].irq_at = (uint32_t)addr; m->S->core[c->n].irq_at_set = 1;
        m->C.emu_stop(uc);
    }
}

EXPORT void gx_hook_return(uc_engine *uc, uint64_t addr, uint32_t size, void *user) {
    gx_core_ctx *c = (gx_core_ctx *)user;
    gx_machine *m = c->m;
    (void)size;
    if (m->S->gic.npend[c->n] && !m->S->core[c->n].pass && deliverable(&m->S->gic, c->n)) {
        m->S->core[c->n].ret_at = (uint32_t)addr; m->S->core[c->n].ret_at_set = 1;
        m->C.emu_stop(uc);
    }
}

/* Core._on_block (irq_mode='blocks'): the core's one block hook. The turn's budget first,
 * as the 20-byte native stub in gx8smp.py counts it; then "an interrupt is deliverable and
 * the I bit is clear -> stop before this block", which gx_turn takes as the place to enter
 * the interrupt. Runs before every block, so the common case (nothing pending) is two
 * loads and two tests. */
EXPORT void gx_hook_block(uc_engine *uc, uint64_t addr, uint32_t size, void *user) {
    gx_core_ctx *c = (gx_core_ctx *)user;
    gx_budget *b = c->budget;
    if (b->left <= 0) { ((fn_emu_stop)b->stop)(uc); return; }
    gx_gic_state *g = c->gic;
    int n = c->n;
    if (g->npend[n] && !g->nactive[n] && deliverable(g, n) && !(rreg(c, c->m->C.reg_cpsr) & CPSR_I)) {
        gx_core_state *s = &c->m->S->core[n];
        s->irq_at = (uint32_t)addr; s->irq_at_set = 1;
        ((fn_emu_stop)b->stop)(uc);
        return;
    }
    b->left -= size;
}

EXPORT void gx_hook_idle(uc_engine *uc, uint64_t addr, uint32_t size, void *user) {
    gx_core_ctx *c = (gx_core_ctx *)user;
    int r0 = c->m->C.reg_r0;
    (void)uc; (void)addr; (void)size;
    uint32_t r4 = rreg(c, r0 + 4);
    if (r4 > 1 && r4 < 0x10000 && rreg(c, r0) < r4 - 1) wreg(c, r0, r4 - 1);
}

/* ---- running one core: Core._go, take_irq, _cpsie_here, _turn_sites ---- */
static int in_ram(uint32_t a) { uint32_t top = a >> 28; return top == 0 || top == 1 || top == 8 || top == 9; }

static int64_t floordiv(int64_t a, int64_t b) {         /* Python's // (b > 0) */
    int64_t q = a / b;
    return (a % b < 0) ? q - 1 : q;
}

/* Order as in Core.take_irq: CPSR first (it switches to the IRQ mode's own SPSR and LR). */
static void take_irq(gx_core_ctx *c, uint32_t old, uint32_t pc) {
    gx_config *C = &c->m->C;
    wreg(c, C->reg_cpsr, (old & ~0x0600FC3Fu) | 0x12 | CPSR_I);
    wreg(c, C->reg_spsr, old);
    wreg(c, C->reg_lr, pc + 4);
    wreg(c, C->reg_pc, C->irq_vector);
    c->m->S->core[c->n].irqs_taken++;
}

static int cpsie_here(gx_core_ctx *c, uint32_t cpsr, uint32_t *new_cpsr, uint32_t *next_pc) {
    gx_machine *m = c->m;
    uint32_t pc = rreg(c, m->C.reg_pc), a = pc & (m->C.ram_size - 1);
    if (!in_ram(pc)) return 0;
    if (cpsr & CPSR_T) {
        uint16_t h; memcpy(&h, m->ram + a, 2);
        if ((h & 0xFFFA) == 0xB662) { *new_cpsr = cpsr & ~((uint32_t)(h & 7) << 6); *next_pc = pc + 2; return 1; }
    } else {
        uint32_t w = ram32(m, a);
        if ((w & 0xFFFFFE3F) == 0xF1080000 && (w & 0x80)) { *new_cpsr = cpsr & ~(w & 0x1C0); *next_pc = pc + 4; return 1; }
    }
    return 0;
}

static int go(gx_core_ctx *c, int64_t count) {
    gx_machine *m = c->m;
    gx_config *C = &m->C;
    gx_core_state *s = &m->S->core[c->n];
    s->wfi_set = 0;
    uint32_t pc0 = rreg(c, C->reg_pc);
    uint32_t thumb = rreg(c, C->reg_cpsr) & CPSR_T;
    int64_t start = count == 1 ? 1 : count * C->bytes_per_insn;     /* 1 = exactly one block */
    c->budget->left = start;
    m->starts++;
    int err = C->emu_start(c->uc, pc0 | (thumb ? 1 : 0), 0xFFFFFFFC, 0, 0);
    if (m->py_error) return 0;                  /* a Python hook raised: nothing more is done */
    if (err) {
        if (s->state == ST_RUN) { s->state = ST_DEAD; s->why = WHY_EMU_ERROR; s->why_a = (uint32_t)err; s->why_b = rreg(c, C->reg_pc); }
        return 0;
    }
    s->insns += (uint64_t)floordiv(start - c->budget->left, C->bytes_per_insn);
    if (s->state != ST_RUN) return 0;
    uint32_t pc = rreg(c, C->reg_pc);
    if (s->wfi_set && pc == s->wfi + 2) { s->state = ST_SLEEP; s->why = WHY_WFI; s->why_a = s->wfi; return 0; }
    if (pc == pc0 && count > 1 && in_ram(pc)) {
        const uint8_t *p = m->ram + (pc & (C->ram_size - 1));
        int parked = thumb ? (p[0] == 0xFE && p[1] == 0xE7) : (p[0] == 0xFE && p[1] == 0xFF && p[2] == 0xFF && p[3] == 0xEA);
        if (parked) { s->state = ST_PARKED; s->why = WHY_PARKED; s->why_a = pc; return 0; }
    }
    return 1;
}

static void miss(gx_machine *m, int n, uint32_t pc) {
    gx_state *S = m->S;
    if (S->nmissed < MAXMISS) { uint32_t *e = S->missed[S->nmissed++]; e[0] = m->cur_turn; e[1] = (uint32_t)n; e[2] = pc; }
}

/* One turn of one core. Returns 1 if the core did any work. Core.turn + _turn_sites. */
EXPORT int gx_turn(gx_machine *m, int n, int64_t quantum, uint32_t turn) {
    gx_core_ctx *c = &m->core[n];
    gx_state *S = m->S;
    gx_gic_state *g = &S->gic;
    gx_core_state *s = &S->core[n];
    gx_config *C = &m->C;
    m->cur_turn = turn;
    m->py_error = 0;
    if (s->state == ST_SLEEP && g->npend[n]) s->state = ST_RUN;
    else if (s->state == ST_SPIN && (deliverable(g, n) || !sched_idle(m, n))) s->state = ST_RUN;
    else if (s->state == ST_PARKED && gx_park_wakes && deliverable(g, n) && !(rreg(c, C->reg_cpsr) & 0x80u)) s->state = ST_RUN;   /* gx8smp.PARK_WAKES */
    if (s->state != ST_RUN) return 0;
    int64_t left = quantum;
    int guard = 0;
    while (left > 0) {
        int blocked = 0;
        if (g->npend[n] && deliverable(g, n)) {
            uint32_t cpsr = rreg(c, C->reg_cpsr), nc, npc;
            if (!(cpsr & CPSR_I)) take_irq(c, cpsr, rreg(c, C->reg_pc));
            else if (cpsie_here(c, cpsr, &nc, &npc)) take_irq(c, nc, npc);
            else blocked = 1;
        }
        s->irq_at_set = s->ret_at_set = 0;
        if (!go(c, left)) {
            if (m->py_error) break;
            if (blocked && s->state == ST_SLEEP) miss(m, n, rreg(c, C->reg_pc));
            break;
        }
        if (s->ret_at_set) {
            uint32_t pc = rreg(c, C->reg_pc);
            if (pc != s->ret_at) { s->state = ST_DEAD; s->why = WHY_RET_LANDED; s->why_a = s->ret_at; s->why_b = pc; break; }
            left = floordiv(c->budget->left, C->bytes_per_insn);
            s->pass = 1;
            int ok = go(c, 1);
            s->pass = 0;
            if (!ok) break;
            continue;
        }
        if (s->irq_at_set) {
            uint32_t pc = rreg(c, C->reg_pc);
            if (pc != s->irq_at) { s->state = ST_DEAD; s->why = WHY_IRQ_LANDED; s->why_a = s->irq_at; s->why_b = pc; break; }
            if (++guard > 4096) { s->state = ST_DEAD; s->why = WHY_STORM; s->why_a = pc; break; }
            left = floordiv(c->budget->left, C->bytes_per_insn);
            continue;
        }
        if (blocked && g->npend[n] && deliverable(g, n) && !(rreg(c, C->reg_cpsr) & CPSR_I)) miss(m, n, rreg(c, C->reg_pc));
        break;
    }
    return 1;
}

/* A Python callback caught an exception: the turn in progress stops as soon as the engine
 * comes back (Unicorn's own binding does the same for its hooks, then re-raises). */
EXPORT void gx_py_error(gx_machine *m) { m->py_error = 1; }

EXPORT uint64_t gx_starts(gx_machine *m) { return m->starts; }

/* ---- set-up ---- */
EXPORT uint32_t gx_machine_size(void) { return (uint32_t)sizeof(gx_machine); }

EXPORT uint32_t gx_layout(uint32_t *out) {      /* for the Python side to check its mirror of gx_state */
    gx_state *z = 0;
    out[0] = sizeof(gx_state);
    out[1] = sizeof(gx_core_state);
    out[2] = sizeof(gx_gic_state);
    out[3] = sizeof(gx_config);
    out[4] = (uint32_t)(uintptr_t)&z->missed;
    out[5] = (uint32_t)(uintptr_t)&z->core;
    out[6] = (uint32_t)(uintptr_t)&z->gic;
    out[7] = (uint32_t)(uintptr_t)&z->gic.pend_irq;
    out[8] = (uint32_t)(uintptr_t)&z->gic.acks;
    out[9] = (uint32_t)(uintptr_t)&z->gic.log_count;
    out[10] = (uint32_t)(uintptr_t)&z->core[1].insns;
    out[11] = (uint32_t)(uintptr_t)&z->timers;
    out[12] = sizeof(gx_timer_state);
    out[13] = (uint32_t)(uintptr_t)&z->timers.periodic;
    out[14] = (uint32_t)(uintptr_t)&z->timers.events;
    out[15] = (uint32_t)(uintptr_t)&z->timers.fired;
    return GX_VERSION;
}

/* fresh = 1: a machine at power-on; 0: the state block was filled by the caller (a loaded
 * snapshot) and only the pointers are set. state->ncores must be set by the caller. */
EXPORT void gx_init(gx_machine *m, gx_state *state, uint8_t *ram, const gx_config *cfg, int fresh) {
    memset(m, 0, sizeof *m);
    m->S = state; m->ram = ram; m->C = *cfg;
    if (fresh) {
        uint32_t ncores = state->ncores;
        memset(state, 0, sizeof *state);
        state->version = GX_VERSION; state->size = sizeof *state; state->ncores = ncores;
        for (int c = 0; c < NC; c++) state->gic.enabled_local[c] = 0xFFFF;   /* SGIs 0-15 on */
    }
}

EXPORT void *gx_core_setup(gx_machine *m, int n, uc_engine *uc, gx_budget *budget) {
    m->core[n].n = n; m->core[n].uc = uc; m->core[n].budget = budget; m->core[n].m = m;
    m->core[n].gic = &m->S->gic;
    m->core[n].skip_write = m->core[n].skip_write_set = 0;
    return &m->core[n];
}

EXPORT int gx_set_ranges(gx_machine *m, const uint32_t *lo, const uint32_t *hi, int n) {
    if (n > MAXRANGES) return 0;
    m->nranges = n;
    for (int i = 0; i < n; i++) { m->range_lo[i] = lo[i]; m->range_hi[i] = hi[i]; }
    return 1;
}

EXPORT int gx_set_special(gx_machine *m, const uint32_t *addr, int n) {
    if (n > MAXSPECIAL) return 0;
    m->nspecial = n;
    for (int i = 0; i < n; i++) m->special[i] = addr[i];
    return 1;
}
