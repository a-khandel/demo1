// Walks the AST from parser.js and computes a number.

import { CalcError } from './errors.js';

export const CONSTANTS = Object.freeze({
  pi: Math.PI,
  e: Math.E,
  tau: 2 * Math.PI,
  phi: (1 + Math.sqrt(5)) / 2,
});

// Trig results this close to zero are floating-point noise (sin(pi), cos(90°)).
const TRIG_EPS = 1e-15;
const snap = (x) => (Math.abs(x) < TRIG_EPS ? 0 : x);

function requireInteger(name, ...xs) {
  for (const x of xs) {
    if (!Number.isInteger(x)) throw new CalcError(`${name} needs whole numbers`);
  }
}

function gcd2(a, b) {
  a = Math.abs(a);
  b = Math.abs(b);
  while (b) [a, b] = [b, a % b];
  return a;
}

// Lanczos approximation, used for factorials of non-integers.
const LANCZOS = [
  0.99999999999980993, 676.5203681218851, -1259.1392167224028,
  771.32342877765313, -176.61502916214059, 12.507343278686905,
  -0.13857109526572012, 9.9843695780195716e-6, 1.5056327351493116e-7,
];
function gamma(z) {
  if (z < 0.5) return Math.PI / (Math.sin(Math.PI * z) * gamma(1 - z));
  z -= 1;
  let x = LANCZOS[0];
  for (let i = 1; i < 9; i++) x += LANCZOS[i] / (z + i);
  const t = z + 7.5;
  return Math.sqrt(2 * Math.PI) * t ** (z + 0.5) * Math.exp(-t) * x;
}

export function factorial(n) {
  if (Number.isInteger(n)) {
    if (n < 0) throw new CalcError('Factorial of a negative integer is undefined');
    if (n > 170) throw new CalcError('Result is too large');
    let r = 1;
    for (let i = 2; i <= n; i++) r *= i;
    return r;
  }
  return gamma(n + 1);
}

function permutations(n, r) {
  requireInteger('nPr', n, r);
  if (n < 0 || r < 0 || r > n) throw new CalcError('nPr needs 0 ≤ r ≤ n');
  let p = 1;
  for (let i = 0; i < r; i++) p *= n - i;
  return p;
}

function combinations(n, r) {
  requireInteger('nCr', n, r);
  if (n < 0 || r < 0 || r > n) throw new CalcError('nCr needs 0 ≤ r ≤ n');
  r = Math.min(r, n - r);
  let c = 1;
  for (let i = 1; i <= r; i++) c = (c * (n - r + i)) / i;
  return Math.round(c);
}

// Each entry: [minArgs, maxArgs, (args, ctx) => number].
// ctx.toRad / ctx.fromRad convert according to the angle mode.
const FUNCTIONS = {
  sin: [1, 1, ([x], c) => snap(Math.sin(c.toRad(x)))],
  cos: [1, 1, ([x], c) => snap(Math.cos(c.toRad(x)))],
  tan: [1, 1, ([x], c) => {
    const cos = snap(Math.cos(c.toRad(x)));
    if (cos === 0) throw new CalcError('tan is undefined here');
    return snap(Math.sin(c.toRad(x))) / cos;
  }],
  sec: [1, 1, ([x], c) => 1 / snap(Math.cos(c.toRad(x)))],
  csc: [1, 1, ([x], c) => 1 / snap(Math.sin(c.toRad(x)))],
  cot: [1, 1, ([x], c) => snap(Math.cos(c.toRad(x))) / snap(Math.sin(c.toRad(x)))],
  asin: [1, 1, ([x], c) => c.fromRad(Math.asin(x))],
  acos: [1, 1, ([x], c) => c.fromRad(Math.acos(x))],
  atan: [1, 1, ([x], c) => c.fromRad(Math.atan(x))],
  atan2: [2, 2, ([y, x], c) => c.fromRad(Math.atan2(y, x))],
  sinh: [1, 1, ([x]) => Math.sinh(x)],
  cosh: [1, 1, ([x]) => Math.cosh(x)],
  tanh: [1, 1, ([x]) => Math.tanh(x)],
  asinh: [1, 1, ([x]) => Math.asinh(x)],
  acosh: [1, 1, ([x]) => Math.acosh(x)],
  atanh: [1, 1, ([x]) => Math.atanh(x)],

  sqrt: [1, 1, ([x]) => Math.sqrt(x)],
  cbrt: [1, 1, ([x]) => Math.cbrt(x)],
  root: [2, 2, ([x, n]) => {
    // Odd roots of negatives are real: root(-8, 3) = -2.
    if (x < 0 && Number.isInteger(n) && n % 2 !== 0) return -(Math.abs(x) ** (1 / n));
    return x ** (1 / n);
  }],
  exp: [1, 1, ([x]) => Math.exp(x)],
  ln: [1, 1, ([x]) => Math.log(x)],
  log: [1, 2, ([x, base]) => (base === undefined ? Math.log10(x) : Math.log(x) / Math.log(base))],
  log2: [1, 1, ([x]) => Math.log2(x)],
  log10: [1, 1, ([x]) => Math.log10(x)],

  abs: [1, 1, ([x]) => Math.abs(x)],
  sign: [1, 1, ([x]) => Math.sign(x)],
  floor: [1, 1, ([x]) => Math.floor(x)],
  ceil: [1, 1, ([x]) => Math.ceil(x)],
  trunc: [1, 1, ([x]) => Math.trunc(x)],
  round: [1, 2, ([x, digits = 0]) => {
    requireInteger('round', digits);
    const f = 10 ** digits;
    return Math.round(x * f) / f;
  }],
  min: [1, Infinity, (xs) => Math.min(...xs)],
  max: [1, Infinity, (xs) => Math.max(...xs)],
  hypot: [1, Infinity, (xs) => Math.hypot(...xs)],
  gcd: [1, Infinity, (xs) => { requireInteger('gcd', ...xs); return xs.reduce(gcd2); }],
  lcm: [1, Infinity, (xs) => {
    requireInteger('lcm', ...xs);
    return xs.reduce((a, b) => (a === 0 || b === 0 ? 0 : Math.abs(a * b) / gcd2(a, b)));
  }],
  fact: [1, 1, ([x]) => factorial(x)],
  nPr: [2, 2, ([n, r]) => permutations(n, r)],
  nCr: [2, 2, ([n, r]) => combinations(n, r)],
};

export const FUNCTION_NAMES = Object.freeze(Object.keys(FUNCTIONS));

const has = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);

function lookup(name, pos, ctx) {
  if (has(CONSTANTS, name)) return CONSTANTS[name];
  if (has(ctx.vars, name)) return ctx.vars[name];
  if (has(FUNCTIONS, name)) throw new CalcError(`${name} needs parentheses, e.g. ${name}(…)`, pos);
  if (name === 'ans') throw new CalcError('No previous answer yet', pos);
  throw new CalcError(`Unknown variable "${name}"`, pos);
}

function check(value, pos) {
  if (Number.isNaN(value)) throw new CalcError('Math domain error', pos);
  if (!Number.isFinite(value)) throw new CalcError('Result is undefined or too large', pos);
  return value;
}

function evalNode(node, ctx) {
  switch (node.type) {
    case 'num':
      return node.value;
    case 'var':
      return lookup(node.name, node.pos, ctx);
    case 'unary': {
      const x = evalNode(node.arg, ctx);
      if (node.op === '-') return -x;
      if (node.op === '+') return x;
      return check(Math.sqrt(x), node.pos);
    }
    case 'postfix': {
      const x = evalNode(node.arg, ctx);
      return node.op === '%' ? x / 100 : check(factorial(x), node.pos);
    }
    case 'binary': {
      const a = evalNode(node.left, ctx);
      const b = evalNode(node.right, ctx);
      switch (node.op) {
        case '+': return check(a + b, node.pos);
        case '-': return check(a - b, node.pos);
        case '*': return check(a * b, node.pos);
        case '/':
          if (b === 0) throw new CalcError('Division by zero', node.right.pos);
          return check(a / b, node.pos);
        case 'mod':
          if (b === 0) throw new CalcError('Modulo by zero', node.right.pos);
          return ((a % b) + b) % b;
        case '^':
          if (a === 0 && b < 0) throw new CalcError('Division by zero', node.pos);
          return check(a ** b, node.pos);
      }
      throw new CalcError(`Unknown operator "${node.op}"`, node.pos);
    }
    case 'call': {
      const args = node.args.map((a) => evalNode(a, ctx));
      if (!has(FUNCTIONS, node.name)) {
        // x(2) with a variable x means x * 2.
        if (args.length === 1 && (has(CONSTANTS, node.name) || has(ctx.vars, node.name))) {
          return check(lookup(node.name, node.pos, ctx) * args[0], node.pos);
        }
        throw new CalcError(`Unknown function "${node.name}"`, node.pos);
      }
      const [min, max, fn] = FUNCTIONS[node.name];
      if (args.length < min || args.length > max) {
        const want = min === max ? `${min}` : max === Infinity ? `at least ${min}` : `${min}–${max}`;
        throw new CalcError(`${node.name} takes ${want} argument${want === '1' ? '' : 's'}`, node.pos);
      }
      try {
        return check(fn(args, ctx), node.pos);
      } catch (err) {
        if (err instanceof CalcError && err.position < 0) err.position = node.pos;
        throw err;
      }
    }
    case 'assign': {
      if (has(CONSTANTS, node.name) || has(FUNCTIONS, node.name)) {
        throw new CalcError(`Cannot assign to "${node.name}"`, node.pos);
      }
      const value = evalNode(node.value, ctx);
      ctx.vars[node.name] = value;
      return value;
    }
  }
  throw new CalcError(`Unknown node "${node.type}"`, node.pos);
}

/**
 * @param {object} ast  from parse()
 * @param {{angle: 'rad'|'deg', vars: Record<string, number>}} options
 */
export function evaluateAst(ast, { angle, vars }) {
  const deg = angle === 'deg';
  const ctx = {
    vars,
    toRad: deg ? (x) => (x * Math.PI) / 180 : (x) => x,
    fromRad: deg ? (x) => (x * 180) / Math.PI : (x) => x,
  };
  const result = evalNode(ast, ctx);
  // Trim binary floating-point noise (0.1 + 0.2, sin(30°)) from non-integers.
  const clean = Number.isInteger(result) ? result : Number(result.toPrecision(15));
  if (ast.type === 'assign') vars[ast.name] = clean;
  return clean === 0 ? 0 : clean; // never return -0
}
