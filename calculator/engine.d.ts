/**
 * Calculator engine API — the contract between calculator/engine.js (the
 * implementation), its node:test suite, and the UI in calculator/ui/.
 *
 * engine.js is a plain ES module with no DOM access, so it runs unchanged in
 * the browser and under `node --test`.
 *
 * ── Expression grammar accepted by evaluate() ──────────────────────────────
 *
 * Precedence, lowest to highest:
 *   1. + -                 binary, left-associative
 *   2. * / × ÷ ·           binary, left-associative; also implicit multiplication
 *                          between adjacent operands: 2π, 3(4), (1+2)(3), 2sin(30), 2ans
 *   3. unary + -           so -2^2 = -4 and 2^-1 = 0.5
 *   4. ^                   binary, right-associative: 2^3^2 = 512
 *   5. postfix ! %         factorial (non-negative integers only, n ≤ 170);
 *                          percent divides by 100: 50% = 0.5
 *   6. atoms               numbers, constants, function calls, ( … )
 *
 * Numbers:    123, 1.5, .5, 1e-3, 2.5E10   (no thousands separators)
 * Constants:  pi, π, e, ans                (case-insensitive)
 * Functions:  sin cos tan asin acos atan   (trig use options.angleMode)
 *             sinh cosh tanh
 *             ln (base e), log (base 10), exp
 *             sqrt, √ (also prefix without parens: √9), cbrt
 *             abs, floor, ceil, round
 *             Function arguments must be parenthesised, except √.
 * Whitespace is ignored. Unbalanced trailing "(" are auto-closed: "2*(3+4" = 14.
 * The minus sign "−" (U+2212) is accepted as "-".
 */

export type AngleMode = "deg" | "rad";

export type EngineErrorCode =
  | "EMPTY"          // expression is blank
  | "SYNTAX"         // unexpected token, stray ")", missing operand, …
  | "UNKNOWN_NAME"   // identifier that is not a constant or function
  | "DIV_BY_ZERO"    // x / 0 (and x ÷ 0)
  | "DOMAIN"         // sqrt(-1), ln(0), asin(2), (-1)!, 2.5!, tan(90) in deg
  | "OVERFLOW";      // result is ±Infinity or NaN for any other reason

export interface EngineError {
  code: EngineErrorCode;
  /** Short human-readable message suitable for the display, e.g. "Division by zero". */
  message: string;
  /** 0-based index into the input where the problem was detected, when known. */
  position?: number;
}

export type EvalResult =
  | { ok: true; value: number; /** format(value) */ text: string }
  | { ok: false; error: EngineError };

export interface EvaluateOptions {
  /** Unit for trig input and inverse-trig output. Default "rad". */
  angleMode?: AngleMode;
  /** Value substituted for `ans`. Default 0. */
  ans?: number;
}

/**
 * Parse and evaluate an expression. Pure: never throws, never mutates state.
 * Results within 1e-12 of an integer from trig are snapped (sin(180°) = 0).
 */
export function evaluate(expr: string, options?: EvaluateOptions): EvalResult;

export interface FormatOptions {
  /** Maximum significant digits. Default 12. */
  precision?: number;
}

/**
 * Format a number for the display.
 * - Rounds to `precision` significant digits and strips trailing zeros: 0.1+0.2 → "0.3".
 * - Uses plain notation when 1e-9 ≤ |n| < 1e15 (or n is 0), otherwise
 *   scientific as "1.23e+20" / "4.5e-12".
 * - Never returns "-0". NaN → "Error", ±Infinity → "Infinity" / "-Infinity".
 */
export function format(n: number, options?: FormatOptions): string;

export interface HistoryEntry {
  expr: string;
  /** Formatted result, or the error message if evaluation failed. */
  result: string;
  ok: boolean;
}

/**
 * Stateful wrapper the UI uses: owns ans, memory, angle mode and history.
 * Created with createCalculator(); all methods are synchronous.
 */
export interface Calculator {
  angleMode: AngleMode;
  /** Last successful result; starts at 0. Errors do not change it. */
  readonly ans: number;
  /** Memory register; starts at 0. */
  readonly memory: number;
  /** Newest last. Capped at maxHistory entries (oldest dropped). */
  readonly history: readonly HistoryEntry[];

  /**
   * evaluate(expr, { angleMode, ans }); on success sets ans. Appends to history
   * on both success and error (blank "EMPTY" input is not recorded).
   */
  run(expr: string): EvalResult;

  /** M+ / M- / MS / MR / MC. Add/subtract/store take a value (usually the current display). */
  memoryAdd(value: number): void;
  memorySubtract(value: number): void;
  memoryStore(value: number): void;
  memoryRecall(): number;
  memoryClear(): void;

  clearHistory(): void;
}

export interface CalculatorOptions {
  angleMode?: AngleMode;  // default "deg" — what users expect from a desk calculator
  maxHistory?: number;    // default 100
}

export function createCalculator(options?: CalculatorOptions): Calculator;
