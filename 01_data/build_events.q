/ =====================================================================
/ build_events.q  --  Topic 10, Handoff 01 (Person 1: Data & Kdb+/q)
/
/ Builds one row per AGGRESSIVE (marketable) lit trade event from the
/ course NYSE Daily TAQ kdb+ database (tables: trade, nbbo), attaches
/ the NBBO observable STRICTLY BEFORE the trade, and the NBBO midpoint
/ in force at several post-trade horizons.
/
/ Source  : tcps://tpr-mscf-kx.tepper.cmu.edu:5000  (Daily TAQ, 2020.02)
/ Usage   : a q session (or PyKX q-first notebook) with a handle `h`
/           to the TAQ server, then
/             \l build_events.q          / defines params + functions
/             e:h(evt;2020.02.03;syms;hz;hn;cs;win)   / one date
/           run_build.py loops over all dates and writes parquet.
/ Times   : TAQ `time` is a timespan since midnight, America/New_York.
/ Sizes   : trade `size` in shares; nbbo `bsize`/`asize` in round lots
/           (1 lot = 100 shares).
/ =====================================================================

/ ---------------- parameters (recorded in data_dictionary.md) --------
syms:`BAC`CSCO`ORCL`MU`NFLX`TSLA`AMZN            / instruments
cs:" @FI"                                        / eligible sale conditions: regular, regular(UTP), ISO, odd lot
win:0D09:35 0D15:55                              / event window (excludes open/close auctions)
hz:0D00:00:01 0D00:00:05 0D00:00:30 0D00:01 0D00:05   / outcome horizons
hn:`1s`5s`30s`60s`300s                           / horizon labels used in column names
maxage:0D00:00:01                                / pre-trade quote older than this is flagged stale
close:0D16:00                                    / end of regular session
gap:0D00:00:00.0001                              / max inter-print gap within one aggressive event (100us; team decision 2026-12-05)

/ ---------------- evt: events for one date (executes on the server) --
/ dt:date  s:syms  hz:horizons  hn:labels  cs:conditions  w:window  gap:max inter-print gap
evt:{[dt;s;hz;hn;cs;w;gap]
 / 1. lit prints with eligible sale conditions, regular session.
 /    Off-exchange (ex="D", FINRA TRF) prints are dropped: they are
 /    reported with delay and mostly internalised, not lit aggression.
 t:select sym,time,price,size,cond,ex from trade
   where date=dt,sym in s,time within 0D09:30 0D16:00,not ex="D",cond in cs;
 / 2. tick test on the lit print sequence (starts 09:30 so 09:35 trades
 /    have history): +1 uptick/zero-uptick, -1 downtick/zero-downtick.
 t:update tick:0^\-1 0N 1@1+signum 0f^price-prev price by sym from t;
 t:select from t where time within w;
 / 3. every NBBO update is kept so the as-of join returns the quote truly
 /    in force; validity is judged afterwards (not by filtering quotes).
 q:select sym,time,qtime:time,bid,ask,bsize,asize from nbbo where date=dt,sym in s;
 q:update `g#sym from q;
 / 4. STRICT pre-trade match: probe 1ns before the trade, so an NBBO
 /    update stamped at the same nanosecond as the trade is NOT used.
 t:update time:time+0D00:00:00.000000001 from
   aj[`sym`time;update time:time-0D00:00:00.000000001 from t;q];
 t:update mid:.5*bid+ask from t;
 / 5. Lee-Ready sign: quote rule vs pre-trade mid, tick test at the mid
 /    or when no pre-trade quote exists.
 t:update side:?[(null mid)|price=mid;tick;?[price>mid;1;-1]],
   smethod:?[null mid;`tick_noquote;?[price=mid;`tick;`quote]] from t;
 / 6. tie-breaking / parent-order reconstruction: consecutive prints of the
 /    same sym with the same side and an inter-print gap <= gap form ONE
 /    event (a sweep "counts once"). gap=0 merges identical timestamps only.
 /    Event time, pre-trade quote and sign come from the FIRST print, so
 /    depth is measured before the parent order touched the book.
 t:update cid:sums not (side=prev side)&(time-prev time)<=gap by sym from t;
 e:0!select time:first time,tlast:last time,side:first side,
   price:size wavg price,worst:(first side)*max side*price,size:sum size,
   nprint:count i,nvenue:count distinct ex,iso:max cond="F",smethod:first smethod,
   bid:first bid,ask:first ask,bsize:first bsize,asize:first asize,qtime:first qtime
   by sym,cid from t;
 e:delete cid from update nside:count i by sym,time from e;   / >1 => buy and sell events share a timestamp
 / 7. pre-trade book measures (all known strictly before the trade)
 e:update mid:.5*bid+ask,sprd:ask-bid,depth:bsize+asize,qage:time-qtime,
   prevalid:(bid>0)&(ask>=bid)&(bsize>0)&asize>0,locked:ask=bid from e;
 / 7b. prior limit-order churn in the 1s window [time-1s, time), strictly
 /     before the event: number of NBBO updates, and the volume of top-of-
 /     book size changes sum(|d bsize|+|d asize|) in round lots.
 q:update cv:sums 0^(abs bsize-prev bsize)+abs asize-prev asize by sym from q;
 qt:exec time by sym from q; qc:exec cv by sym from q;
 ix:{[x;t] x bin t-0D00:00:00.000000001};        / index of last update strictly before t
 e:update i1:ix[qt first sym;time],i0:ix[qt first sym;time-0D00:00:01] by sym from e;
 e:delete i0,i1 from update nquote_1s:i1-i0,
   churn_1s:"f"$(0^qc[first sym] i1)-0^qc[first sym] i0 by sym from e;
 / 8. post-trade outcome: NBBO in force at time+h (latest update <= time+h)
 f:{[e;q;h;n]
  r:aj[`sym`time;select sym,time:time+h from e;q];
  v:(r[`bid]>0)&(r[`ask]>=r`bid)&(r[`bsize]>0)&r[`asize]>0;
  (`$("mid_";"qt_";"ok_";"xs_"),\:string n)!(.5*r[`bid]+r`ask;r`qtime;v;r[`time]>0D16:00)};
 e:e,'flip raze f[e;q]'[hz;hn];
 / 9. bookkeeping
 e:update seq:til count i by sym from e;
 e:update date:dt,oddlot:size<100 from e;
 `date`sym`seq xcols e}

/ ---------------- rawq: raw NBBO records in a time range (spot checks) -
rawq:{[dt;s;t0;t1] select time,bid,ask,bsize,asize from nbbo where date=dt,sym=s,time within (t0;t1)}

/ ---------------- strictfx: why the strict (<) match matters ----------
/ For eligible lit prints, compare the naive as-of quote (time <= trade)
/ with the strict one (time < trade). A same-nanosecond NBBO update is
/ usually the trade's own footprint on the book (look-ahead).
strictfx:{[dt;s;cs;w]
 t:select sym,time from trade where date=dt,sym in s,time within w,not ex="D",cond in cs;
 q:update `g#sym from select sym,time,qtime:time,bid,ask,bsize,asize from nbbo where date=dt,sym in s;
 a:aj[`sym`time;t;q];
 b:aj[`sym`time;update time:time-0D00:00:00.000000001 from t;q];
 t:update samens:a[`qtime]=time,
   middiff:(.5*a[`bid]+a`ask)<>.5*b[`bid]+b`ask,
   depdiff:(a[`bsize]+a`asize)<>b[`bsize]+b`asize from t;
 update date:dt from 0!select prints:count i,samens:sum samens,pct_samens:avg samens,
   pct_mid_differs:avg middiff,pct_depth_differs:avg depdiff by sym from t}

/ ---------------- rawqa: raw / filter-stage counts (server side) -----
rawqa:{[dt;s;cs;w]
 t:select sym,time,size,cond,ex from trade where date=dt,sym in s;
 0!select raw:count i,
   regular:sum time within 0D09:30 0D16:00,
   inwin:sum time within w,
   inwin_offex:sum (time within w)&ex="D",
   inwin_badcond:sum (time within w)&(not ex="D")&not cond in cs,
   eligible_prints:sum (time within w)&(not ex="D")&cond in cs
   by date:dt,sym from t}

/ ---------------- evtqa: event-level counts (client side) ------------
evtqa:{[e;maxage]
 0!select events:count i,
   dup_id:(count i)-count distinct flip (sym;seq),
   nomatch:sum null bid,
   invalid_pre:sum not prevalid,
   stale_pre:sum qage>maxage,
   side0:sum side=0,
   side_tick:sum smethod in `tick`tick_noquote,
   mixed_ts:sum nside>1,
   xs_300s:sum xs_300s,
   bad_60s:sum not ok_60s,
   usable_60s:sum prevalid&(side<>0)&(qage<=maxage)&ok_60s&not xs_60s
   by date,sym from e}

/ ---------------- coverage: usable share by 30-minute bucket ---------
coverage:{[e;maxage]
 e:update usable:prevalid&(side<>0)&(qage<=maxage)&ok_60s&not xs_60s from e;
 0!select events:count i,usable:sum usable,pct:avg usable,
   med_depth:med depth,med_sprd:med sprd,med_qage_ms:med 1e-6*"j"$qage
   by sym,bucket:0D00:30 xbar time from e}
