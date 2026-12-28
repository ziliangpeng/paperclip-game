# C01 Processor evaluator: PCG-026 coverage and error proof

Scope: `ENG-TRUST-OPS-CREATIVITY` — allocation, speed, and allocation state
only. No C03 generation, scenario pass, or change to the evaluator. The native
validation platform is Linux x86_64, the platform of the required Rust job.
The source under analysis is `libm 0.2.16` with default features off and
`force-soft-floats` on, crate SHA-256
`b6d2cec3eae94f9f509c767b45932f1ada8350c4bdb85af2fcab4a3c14807981`.
The source proofs below are separate from the native reference observations.

## Counts, conversion, and finite range

- `IntegralAmount` is `Amount`'s arbitrary-precision signed mantissa, tested
  divisible by `10^18`. `ProState` stores Processor, Memory, and Trust this
  way, not as `SafeU64`. The old snapshot shapes (V1/V2/V3 in `snapshot.rs`)
  also store these types. Migration preserves the counts and initializes the
  C01-only fields without evaluating a curve. Existing restore checks require
  nonnegative counts; they do not reapply allocation capacity or the curve's
  bound to stored data. `Amount::parse` guards the *encoding* at 16 KiB; this
  admits `2^923`, its neighbors, and counts substantially greater than it.
- For fresh play at HEAD, both manual and automatic conversion spend one Wire
  per produced clip, and there is no other production route. Initial Wire and
  the unchanged spool length are each 1,000. The checked Wire purchase count
  can record at most `2^53−1` purchases. Thus lifetime clips in such a run are
  at most `1000*2^53`; each award requires a distinct next target, separated
  by at least one clip, so `P <= T <= 2+lifetime < 2^923`. This is an upper
  bound from the current implementation, **not** a rule for retained data,
  other Human paths added later, or a new gameplay cap.
- On every current unlocked Human allocation, the writer checks `P+M<T` on
  the stored exact counts. The only candidate Processor count is `P+1`.
  Since stored `P>=0`, it is at least 1. Each candidate in `[1,2^923]`
  evaluates; one above it yields `processor_evaluator_domain` before any
  game/cursor/console write. This also partitions arbitrary valid historical
  counts, including those that cannot occur in a fresh run. For example with
  `M=1`, `T=P+2` is legal for `P=0,1,U-1,U,U+1`, where `U=2^923`;
  new counts 1, 2, U succeed, `U+1` and `U+2` reject. `T=P+1` is full and
  rejects before evaluation; Memory uses capacity, not the speed evaluator.
  The real migration tests exercise those classes. C03's specified Human
  consumer reads stored speed, not a new allocation route. There is no C03
  consumer at HEAD to claim tested; no Xavier, prestige, Gift, or reset is
  required to produce these historical inputs.
- The conversion finds `e=floor(log2(P))` by a bit-length and exact shifted
  comparison. In the normal binade the grid spacing is `2^(e−52)`. The exact
  integer quotient and remainder on this grid distinguish below, above, and
  at half; at half the odd quotient is incremented, so the chosen significand
  is even. A carry renormalizes and checks exponent 1023. The same method
  uses spacing `2^-1074` for subnormals of the more general ratio helper;
  its overflow midpoint is `2^1024−2^970` (the tie rounds out of range).
  Exact P is gated *before* conversion: `U+1` would round to U. The
  evaluator helper rejects invalid, nonintegral and below-one inputs independently. On the
  accepted interval rounding is monotone and fixes U, so `p<=U` for rounded
  input `p`. For `P>=2` it also fixes 2 and `|p/P−1|<=u`, `u=2^-53`.
- For real `x>=2`, `L=log10(x)`, `Q=x^(11/10)`, their product and
  `S=L*Q+x` are positive and increasing. With `M64=(2^53−1)*2^971`,
  `L(U)<278`, `Q(U)<0.002405*M64`, and `S(U)<0.669*M64`; `R(2U)>1.433*M64`,
  where `R=S−1`. The certificate checks the endpoint enclosures without
  trusting any floating logarithm or power. The error allowances below keep
  every computed stage and the pre-subtraction sum finite, strictly below
  `M64`. This establishes U as the largest safe power-of-two endpoint, not
  the largest possible finite exact integer. At the upper endpoint `scalbn`
  scales by an exact power of two with an exponent below the overflow binade;
  all pow inputs/outputs there and throughout the accepted domain are normal.

## Bounds for the pinned kernels

`RN` means binary64 round-to-nearest-even. For normal results use
`|RN(x)-x|<=u*|x|`; all nonzero kernel intermediates in these reductions are
normal (the input mantissa has 52 fraction bits and the reductions and
polynomials here have bounded depth). We use conservative slack throughout;
all decimal inequalities in the proof are outward bounds, not sample maxima.
Sterbenz's lemma makes subtraction of positive floats within a factor of two
exact. Products of cleared high words also stay exact when the sum of their
significand widths is at most 53. `chop` below means the crate's operation of
clearing the low 32 bits, leaving at most 21 significand bits.

### `log10(p)`, `2<=p<=U`: relative error < `4u`

In crate `src/math/log10.rs`, the high-word range reduction is exact:
`p=2^k*x`, `x` lies in `[0.70710,1.41422]` and `k>=1`. Thus `f=x−1`
is exact and `s=f/(2+f)` satisfies `|s|<0.171574`. The certificate bounds
`sum LG_i*s^(2i) − sum 2*s^(2i)/(2i+1)` for `i` starting at 1 by
`2.7e-18` on this range (16 terms of the series plus a geometric tail).
For rounded `s`, `z=s*s`, `w=z*z` and `r=t1+t2`, use the greatest
relative number of contributing roundings in the positive polynomial:
`|delta_s|<2.01u*|s|`, `|delta_r|<56u*|r_exact_poly|`, `|r|<0.020`.
Here the 56 covers at most 14 factors of the rounded `s`, powers `z,w`,
and the positive multiply/add chains; there is no cancellation.

Let `h=f^2/2` (`h<0.086`, multiplication by 0.5 exact). The real
reconstruction of `ln(x)` is `f−h+s*(h+r_exact_series)`. The high word
`hi=chop(RN(f−h))` is not used on its own: `lo` computes the residual.
`f−hi` is exact by Sterbenz (or both are zero); `|(f−hi)−h_computed|`
is below `2^-21`, from the chop/rounding of `f−h_computed`. The residual
and its final sum are rounded on a small scale (`|lo|<0.019`). In units of
`u`, the absolute error in `hi+lo` is bounded by

```
0.086 + 2^-21 + 0.171574*(2.01*0.106 + 0.086 + 56*0.020)
      + 0.019 + 0.019 + 0.005 < 0.41
```

The last two nontrivial terms cover the correction products/sums and the
absolute polynomial residual respectively. `val_hi=hi*IVLN10HI` and
`y=k*LOG10_2HI` are exact (21+32 and 10+40 bits, respectively). `w=RN(y+val_hi)`; `y−w` is exact
by Sterbenz because `|val_hi|<0.147<y/2` (bound `hi` using the range of
`f−f²/2`). The following `(y−w)+val_hi` sum recovers the rounding residual;
rounding this small sum costs at most `u²*|y+val_hi|`. The low correction
combines terms bounded separately by `4e-10`, `1e-11`, and `0.009`, before
adding the lost high-sum residual. The two split-constant absolute errors
are below `2e-27` and `3e-29`. Consequently pre-final absolute error is
less than `(0.41*0.435+0.09)u < 0.27u`; final rounding adds at most
`u` relative. Since `log10(p)>0.3`, this is below `4u` relative.

### Two callable `pow` reductions: relative error < `5u` each

The two invocations use `(m,RN(11/10))`, `1<=m<2`, and
`(2,RN(j/10))`, `j=0,...,9`. The following bounds are relative to the
**actual dyadic exponents**. `x=1` and `y=0` are exact short circuits.
For `x=2` the logarithm split is exactly `(1,0)`; at `y=0.5` the special
branch uses the pinned `sqrt(2)`, checked natively and by the integer
square-root rounding boundary and exact fixed-point operations in the certificate. There are no other
special exponent branches in this set.

1. In `src/math/pow.rs`, exact high-word reduction gives `x=2^n*a`
   with `n=0 or 1`, `b=BP[k]` equal to 1 or 1.5, `|s=(a−b)/(a+b)|<0.102`,
   and `a−b` exact. Let `H,L` be `t_h,t_l` of `a+b`. `H−b` is exact
   (a small dyadic on the high-word grid), and then `a−(H−b)` is exact
   by Sterbenz. Thus `H+L=a+b`, `|L|<2^-19`, `1.86<H<3.24`. If `v=RN(1/RN(a+b))` and
   `ss=RN((a−b)*v)`, then `|ss-s|<=3.01u*|s|`. `sh=chop(ss)` and
   `sh*H` has at most 42 significand bits. `(a−b)−sh*H` is exact by
   Sterbenz when nonzero; the operands have the same sign and their ratio
   differs from one by less than `2^-18`. The residual after subtracting
   `sh*L` is less than `2^-22` in magnitude (the chop of `ss`
   is less than `2^-24`, scaled here by `a+b < 3.24`). The multiplication of `sh*L`,
   residual subtraction and multiplication by `v` charge at most
   `10^-6*u` absolute, including `v`'s at most `2.01u` relative error on
   the residual. It follows that `sh+sl` differs from `s` by `<10^-6*u`.
2. Let `A(s)=sum_{k>=2} 3*s^(2k)/(2k+1)`. The certificate verifies
   the crate's six-coefficient polynomial for `A` within `4.2e-21`.
   `|A|<0.000066`, all coefficients positive. The `s2=ss*ss` powers and
   rounded positive polynomial under `|ss−s|<=3.01u*|s|` contribute
   `<72u*0.000066`; the rounding of `sl*(sh+ss)` and its accumulation
   costs `<0.000068u`. With the polynomial error and the replacement of
   `s^2−sh^2` by `sl*(sh+ss)`, `sh^2+r` differs from `s^2+A(s)` by
   `<0.005u`. The `sh^2` product is exact. For the chop of `3+sh^2+r`,
   the residual `T_L=r−((T_H−3)−sh^2)` cancels the earlier roundings;
   `T_H−3` is exact. The next two subtractions cost `<0.00014u` absolute
   because their magnitudes are `<0.000068` and `<2^-19`. Thus the split
   approximates `3+s^2+A(s)` within `0.006u`. The product of the high
   pieces `sh*T_H` is exact. The low multiplication/addition
   `sl*T_H+T_L*ss` plus using `ss` in the tiny `T_L` term, chopping
   the resulting sum and recovering its residual leave an error
   `<0.002u` in `p_h+p_l` from `3*atanh(s)`: multiply the `0.006u`
   split error by `|s|<0.102`, add `3.02*10^-6*u`, and bound the remaining
   operations with `|sl|<2^-24`, `|T_L|<2^-19`, and `|p_l|<2^-22`.
3. `z_h=CP_H*p_h` is exact (24+21 bits). The rounding and coefficient errors
   in the terms `CP_L*p_h + CP*p_l + DP_L[k]` are on scale `<2^-20`,
   using `|CP_H+CP_L−2/(3 ln 2)|<3e-25` and the `DP` split error `<8e-25`.
   In recovering `t2` from the coarse high sum `t1`, `t1−n` and subtracting
   `DP_H[k]` use the same small exact high-word lattice (or Sterbenz).
   The next subtraction from `z_h` and residual reconstruction cost
   `<2^-17*u`: each has magnitude `<2^-20`, because the coarse sum is
   within one high-word step plus a normal rounding of the full sum.
   Therefore the real sum `t1+t2` differs from `log2(x)` by `<0.004u`
   absolute. Multiplying by `y` uses an exact `y1*t1` (21+21 bits), with
   two low products and an addition on scale `<2^-19`. The resulting split
   `p_h+p_l` approximates `y*log2(x)` within `0.005u` absolute.
4. The selected reduction integer is 0 or 1. When 1 is taken, `p_h−1`
   is exact by Sterbenz for `p_h>=0.5`; just below 0.5 it is exact on
   the product's at-most-42-significand-bit lattice. Selection may differ at the half boundary, but the residual
   in either applicable representation has absolute magnitude `<0.500000478`
   (the high-word selection threshold for rounding upward is
   `0.5 + 2^-21`). Let `t` be the
   chopped high part of `p_h+p_l` after reduction. Its product `t*LG2_H`
   is exact (21+21 bits). The correction `(p_l−(t−p_h))*LG2+t*LG2_L`
   restores the low term, with `<2^-17*u` extra absolute error (all
   low terms `<2^-20`, and split `ln 2` error `<2e-25`). Hence `z+w`
   approximates the intended reduced natural exponent within `0.004u`.
   Here `z=RN(high+low)`, `w=low−(z−high)`, `|z|<0.346574`, and
   `|w|<0.347u`. To handle `z−high` even when `high=0`, use the exact
   subtraction (the chop preserves the sign and the correction is within
   `2^-19` of the high term in relative magnitude, or both terms are zero).
5. Put `D(z)=z*c/(2−c)` where `c=z−sum P_i*z^(2i)`. Then the
   source uses `−D` in `r`; with the exact polynomial it gives
   `exp(z)=1+z+D(z)` before the low exponent correction. The certificate
   bounds the `z*coth(z/2)` polynomial residual by `2.1e-18` (the formula
   uses its limiting value at 0). Its error in `D` is no greater than
   `0.263 * 2.1e-18`, using `|c|<0.368` and differentiating the rational
   expression. To check the binary64 arithmetic, use `|z|<0.347`,
   `|sum P_i*z^(2i)|<0.021`, `|D|<0.079`, `2−c>1.632`.
   Summing absolute monomial errors (count the power formation, Horner,
   and outer multiplication per monomial) bounds their polynomial
   evaluation error by `0.13u`; the subtraction forming `c` adds `0.368u`.
   This charges `<0.132u` in `D`, plus `<0.238u` for the rounded
   numerator, denominator and division. The `w+z*w` term approximates
   the effect of the low exponent by using `1+z` for the derivative;
   the residual is `<0.069*0.347u` plus a term below `u^2` (Taylor).
   Subtracting the correction from `D` costs `<0.080u`; subtracting `z`
   costs `<0.427u`. The combined absolute pre-final error is `<0.92u`,
   including the exponent split error scaled by `exp(0.347)<1.42` and
   the polynomial residual. Final rounding is relative `u`. The reduced
   exponential is `>0.707`; the last exact power-of-two scaling preserves
   relative error. This is below the advertised conservative `5u` bound.

## Composite and final grid

For `P>=2`, `R>=P−1>=1`. For in-domain binary64 `p`, compare first to
`R(p)`; its `LQ` term is bounded by `R(p)`, since `p−1>=0`. The final
subtraction multiplies an error *on the whole pre-subtraction sum* by at
most `(R(p)+1)/R(p)<=2`, not the relative error of every preceding term.

- Conversion moves `log10(P)` relatively by `<1.45u` (`ln(2)>0.693`),
  `P^(11/10)` by `<1.11u`, and contributes `<2u` directly from the `+P`
  term (`P/R<=2`). Equivalently, the relative continuous change directly
  from P conversion is bounded by `4.57u` including cross terms.
- Exact `p=m*2^e` gives `p^(11/10)=m^(11/10)*2^(j/10)*2^K` with
  `11e=10K+j`. The literal 1.1 has exponent error `<0.81u`; each of the
  ten `RN(j/10)` exponent errors is `<=0.4u`. Thus their combined relative
  contribution is `<0.85u`, since `ln(m),ln(2)<0.694`. The two pinned pow
  errors and the multiplication contribute at most `5u+5u+u` to first
  order; `scalbn` is exact for these positive normal results. With cross
  terms this gives relative error `<11.86u` for Q at p.
- The log error `<4u`, Q error `<11.86u`, and product rounding `u` give
  product error `<16.87u` relative. Adding the exact p costs rounding
  `u*(R(p)+1)` plus a cross term; subtracting one costs `u` relative to
  that approximate positive result. So `|R_hat-R(p)|<20u*R(p)`; combined
  with conversion (including cross terms), `|R_hat−R(P)|<25u*R(P)`.
  This is strictly within `32u=2^-48`. The positive pre-subtraction
  stages can use the same allowances times their real magnitudes for the
  endpoint/finite proof. At `P=1` all stages are explicitly `1,0,1,0`
  (P, L, Q, R), so the absolute error is exactly zero, including after
  multiplication by any finite multiplier. Fresh stored speed 1 is a
  distinct state. There is no integral input in `(1,2)`.
- The implementation converts the final dyadic `R_hat` exactly once,
  taking `floor(R_hat*10^18)` with BigInt for nonnegative output. If
  `G=10^-18` this adds absolute error `<G`, so the final bound is
  `2^-48*R(P)+G` (zero at exact P=1). At most 309 whole digits and 18
  fractional digits fit comfortably inside the encoding guard. This is
  **not** proof that the stored grid point is the mathematical grid floor;
  certify a reference floor/ceiling comparison only when an independently
  enclosed result and the combined error separate it from the boundary.
  Exact dyadic grid ties and nearest binary64 to decimal-only grid points
  are different. Unseparated cases are indeterminate, not automatic passes
  for claimed floor equivalence. The stage/Amount bit and canonical-string
  replays remain exact checks even for indeterminate comparisons.
- After a successful Processor allocation this value replaces the previous
  speed, not an increment. Memory, ticks, failed commands, and restore do
  not recompute or accumulate it. Repeated P inputs use the same RN sequence
  and exact final conversion, so repeated evaluation is bit/Amount identical.

Run the exact arithmetic certificate independently of any native output with
`python3 -B tests/data/m2-c01-evaluator/check_kernel_bounds.py`. On a clean
tracked Linux x86_64 HEAD, `python3 -B scripts/check_m2_c01_evidence.py`
runs the actual locked crate, records the exact stage bits and stored Amounts,
and compares all historical requests against their checked-in native rows.
The temporary v2 references use outward-rounded Decimal intervals with a
384/512/768-digit retry schedule, independent of native error outcomes.
The CI log retains `NATIVE_C01` and `RAW_C01` rows, `C01_ORACLE` diagnostics,
and the `NATIVE_M2_C01_EVALUATOR_EVIDENCE` provenance and hash manifest.
