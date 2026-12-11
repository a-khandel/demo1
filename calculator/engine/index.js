// Public API of the calculator engine. The UI should import only from here.
//
//   import { evaluate, formatNumber, CalcError } from '../engine/index.js';
//
//   const vars = { ans: 0 };
//   evaluate('2(3 + 4)^2', { angle: 'deg', vars });   // 98
//   evaluate('x = sin(30)', { angle: 'deg', vars });  // 0.5, and vars.x === 0.5
//   formatNumber(1 / 3);                               // "0.333333333333"
//
// Errors (syntax, unknown name, domain, overflow) are thrown as CalcError,
// with `.message` fit to show the user and `.position` (char offset or -1).

import { CalcError } from './errors.js';
import { parse } from './parser.js';
import { evaluateAst, FUNCTION_NAMES, CONSTANTS } from './evaluate.js';

export { CalcError, FUNCTION_NAMES, CONSTANTS };

/**
 * Evaluate an expression string.
 *
 * Supports + - * / ^ (right-assoc), unary minus, postfix ! and %, `mod`,
 * implicit multiplication (2pi, 3(4+1), (1+2)(3+4)), the Unicode keys
 * × ÷ − π √, functions (see FUNCTION_NAMES), constants (see CONSTANTS),
 * and assignment `name = expr`.
 *
 * @param {string} expr
 * @param {{angle?: 'rad'|'deg', vars?: Record<string, number>}} [options]
 *   angle: unit for trig input / inverse-trig output (default 'rad').
 *   vars:  variable values, e.g. { ans, x }. Assignment writes into this
 *          object, so pass the same object across calls to keep variables.
 * @returns {number} a finite number
 * @throws {CalcError}
 */
export function evaluate(expr, options = {}) {
  const angle = options.angle ?? 'rad';
  if (angle !== 'rad' && angle !== 'deg') {
    throw new CalcError(`Unknown angle mode "${angle}"`);
  }
  const vars = options.vars ?? {};
  const ast = parse(String(expr));
  return evaluateAst(ast, { angle, vars });
}

/**
 * Format a result for display: up to `precision` significant digits,
 * trailing zeros removed, exponent notation for very large/small values.
 *
 * @param {number} n
 * @param {number} [precision=12]
 * @returns {string}
 */
export function formatNumber(n, precision = 12) {
  if (!Number.isFinite(n)) return String(n);
  if (n === 0) return '0';
  const abs = Math.abs(n);
  if (abs >= 1e15 || abs < 1e-9) {
    const [mant, exp] = n.toExponential(precision - 1).split('e');
    return `${stripZeros(mant)}e${exp}`;
  }
  return stripZeros(n.toPrecision(precision));
}

function stripZeros(s) {
  return s.includes('.') ? s.replace(/\.?0+$/, '') : s;
}
