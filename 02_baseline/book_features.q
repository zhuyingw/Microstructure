/ =====================================================================
/ book_features.q  --  Topic 10, Handoff 02 (Person 2: features & baseline)
/
/ Pre-trade features that need the raw NBBO update stream and therefore
/ are not in events.parquet. For every event (sym, first-print time t)
/ only NBBO updates with timestamp STRICTLY before t are used, the same
/ strict rule as build_events.q (probe at t - 1ns).
/
/   age_bid, age_ask   time since the last change (price or size) of the
/                      best bid / best ask  -> "time since the last LO
/                      event" on each side of the top of book
/   ofiq_<w>           Cont, Kukanov & Stoikov (2014) order-flow imbalance
/                      summed over NBBO updates in [t-w, t), round lots
/   rv_<w>             realized volatility of the NBBO mid over [t-w, t):
/                      sqrt(sum of squared mid changes) / pre-trade mid, bps.
/                      Mid changes are summed as exact integers (half-cents),
/                      so a window difference of the cumulative sum has no
/                      floating-point cancellation.
/   ret_<w>            log mid change from t-w to t (pre-trade), bps
/   nupd_<w>           number of NBBO updates in [t-w, t)
/
/ Usage: a q session with a handle `h` to the TAQ server (run_build.py
/ connect()), then
/   r:h(bookfx;2020.02.03;syms;e;wins;wn)
/ where e is a table (sym:symbol; seq:long; time:timespan) of events for
/ that date. pull_book_features.py loops over dates and writes parquet.
/ =====================================================================

syms:`BAC`CSCO`ORCL`MU`NFLX`TSLA`AMZN
wins:0D00:00:01 0D00:00:10 0D00:01               / look-back windows
wn:`1s`10s`60s                                  / labels used in column names

/ ---------------- bookfx: one date, executes on the server ------------
/ Self-contained (no globals): it is shipped to the server as h(bookfx;...).
bookfx:{[dt;s;e;wins;wn]
 q:select sym,time,bid,ask,bsize:"j"$bsize,asize:"j"$asize from nbbo where date=dt,sym in s;
 / 1. time of the latest change of each side (price or size), carried forward
 q:update tB:fills ?[(bid<>prev bid)|bsize<>prev bsize;time;0Nn],
          tA:fills ?[(ask<>prev ask)|asize<>prev asize;time;0Nn] by sym from q;
 / 2. CKS order-flow imbalance of update n (in round lots):
 /    e_n = 1(b_n>=b_n-1) qb_n - 1(b_n<=b_n-1) qb_n-1 - 1(a_n<=a_n-1) qa_n + 1(a_n>=a_n-1) qa_n-1
 q:update pb:prev bid,pbs:prev bsize,pa:prev ask,pas:prev asize by sym from q;
 q:update ofi:0^(((bid>=pb)*bsize)+(ask>=pa)*pas)-((bid<=pb)*pbs)+(ask<=pa)*asize from q;
 / 3. mid of the last VALID quote (bid>0, ask>=bid): log mid, and 2*mid in
 /    cents (an integer: NBBO prices are on the penny grid), then cumulative sums
 q:update v:(bid>0)&ask>=bid from q;
 q:update lm:fills ?[v;log .5*bid+ask;0n],m2:fills ?[v;"j"$100*bid+ask;0Nj] by sym from q;
 q:update cofi:sums ofi,cdm:sums 0^{x*x} m2-prev m2 by sym from q;
 / 4. per sym: index of the last update strictly before t, then windows [t-w, t)
 /    hold the updates with index in (i0, i1]; a cumulative sum at index -1 is 0.
 one:{[q;e;wins;wn]
  t:e`time;
  i1:q[`time] bin t-0D00:00:00.000000001;
  r:([] sym:e`sym;seq:e`seq;age_bid:t-q[`tB] i1;age_ask:t-q[`tA] i1);
  f:{[q;t;i1;w;n]
   i0:q[`time] bin t-w+0D00:00:00.000000001;
   (`$("ofiq_";"rv_";"ret_";"nupd_"),\:string n)!(
     "f"$(0^q[`cofi] i1)-0^q[`cofi] i0;
     1e4*(sqrt "f"$(0^q[`cdm] i1)-0^q[`cdm] i0)%q[`m2] i1;
     1e4*q[`lm][i1]-q[`lm] i0;
     i1-i0)};
  r,'flip raze f[q;t;i1]'[wins;wn]};
 raze {[one;q;e;wins;wn;x] one[select from q where sym=x;select from e where sym=x;wins;wn]}[one;q;e;wins;wn] each s}
