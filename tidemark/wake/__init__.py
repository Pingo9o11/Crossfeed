"""Wake: transaction cost analysis.

Structure: "functional core, thin object shell".

* ``shortfall``, ``spreads``, ``markouts`` are pure numeric kernels: numbers in,
  numbers out, no I/O and no hidden state. Each is unit-tested against
  hand-computed values, including the CLAUDE.md worked example.
* ``scorecard.OrderScorer`` is the shell: it looks up benchmarks point-in-time,
  calls the kernels, and packages a validated, provenance-labelled result.

Sign convention everywhere: positive = good for the desk, negative = cost, in
bps of arrival notional (or of the fill price, for markouts).
"""
