// Calculator engine — implements the contract in engine.d.ts.
// Plain ES module, no DOM access: runs in the browser and under `node --test`.

const DEG = Math.PI / 180;
const SNAP_EPS = 1e-12;

class EvalError extends Error {
  constructor(code, message, position) {
    super(message);
    this.code = code;
    this.position = position;
  }
}

const fail = (code, message, position) => {
  throw new EvalError(code, message, position);
};

// Any non-finite intermediate result is an overflow (or NaN "for any other reason").
function finite(value, position) {
  if (!Number.isFinite(value)) fail("OVERFLOW", "Overflow", position);
  return value;
}

function snap(value) {
  const r = Math.round(value);
  return Math.abs(value - r) < SNAP_EPS ? r : value;
}

// ── Tokenizer ────────────────────────────────────────────────────────────────

const NUMBER_RE = /(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?/y;
const IDENT_RE = /[a-zA-Z]+/y;
const OPERATORS = {
  "+": "+", "-": "-", "−": "-",
  "*": "*", "×": "*", "·": "*",
  "/": "/", "÷": "/",
  "^": "^", "!": "!", "%": "%",
  "(": "(", ")": ")",
  "√": "√",
};

function tokenize(src) {
  const tokens = [];
  let i = 0;
  while (i < src.length) {
    const ch = src[i];
    if (/\s/.test(ch)) {
      i++;
      continue;
    }
    NUMBER_RE.lastIndex = i;
    let m = NUMBER_RE.exec(src);
    if (m) {
      const prev = tokens[tokens.length - 1];
      if (prev && prev.type === "num") fail("SYNTAX", "Unexpected number", i);
      tokens.push({ type: "num", value: Number(m[0]), pos: i });
      i += m[0].length;
      continue;
    }
    IDENT_RE.lastIndex = i;
    m = IDENT_RE.exec(src);
    if (m) {
      tokens.push({ type: "name", value: m[0].toLowerCase(), pos: i });
      i += m[0].length;
      continue;
    }
    if (ch === "π") {
      tokens.push({ type: "name", value: "pi", pos: i });
      i++;
      continue;
    }
    if (ch in OPERATORS) {
      tokens.push({ type: "op", value: OPERATORS[ch], pos: i });
      i++;
      continue;
    }
    fail("SYNTAX", `Unexpected "${ch}"`, i);
  }
  return tokens;
}

// ── Functions ────────────────────────────────────────────────────────────────

function domain(name, position) {
  fail("DOMAIN", `Invalid input for ${name}`, position);
}

// Each entry: (x, ctx, pos) => number. ctx.angleMode applies to trig only.
const FUNCTIONS = {
  sin: (x, ctx) => snap(Math.sin(toRad(x, ctx))),
  cos: (x, ctx) => snap(Math.cos(toRad(x, ctx))),
  tan: (x, ctx, pos) => {
    if (ctx.angleMode === "deg" && (((x % 180) + 180) % 180) === 90) domain("tan", pos);
    return snap(Math.tan(toRad(x, ctx)));
  },
  asin: (x, ctx, pos) => {
    if (x < -1 || x > 1) domain("asin", pos);
    return snap(fromRad(Math.asin(x), ctx));
  },
  acos: (x, ctx, pos) => {
    if (x < -1 || x > 1) domain("acos", pos);
    return snap(fromRad(Math.acos(x), ctx));
  },
  atan: (x, ctx) => snap(fromRad(Math.atan(x), ctx)),
  sinh: (x) => Math.sinh(x),
  cosh: (x) => Math.cosh(x),
  tanh: (x) => Math.tanh(x),
  ln: (x, _ctx, pos) => {
    if (x <= 0) domain("ln", pos);
    return Math.log(x);
  },
  log: (x, _ctx, pos) => {
    if (x <= 0) domain("log", pos);
    return Math.log10(x);
  },
  exp: (x) => Math.exp(x),
  sqrt: (x, _ctx, pos) => {
    if (x < 0) domain("sqrt", pos);
    return Math.sqrt(x);
  },
  cbrt: (x) => Math.cbrt(x),
  abs: (x) => Math.abs(x),
  floor: (x) => Math.floor(x),
  ceil: (x) => Math.ceil(x),
  round: (x) => Math.round(x),
};

const toRad = (x, ctx) => (ctx.angleMode === "deg" ? x * DEG : x);
const fromRad = (x, ctx) => (ctx.angleMode === "deg" ? x / DEG : x);

function factorial(n, position) {
  if (n < 0 || !Number.isInteger(n)) fail("DOMAIN", "Factorial needs a non-negative integer", position);
  if (n > 170) fail("OVERFLOW", "Overflow", position);
  let result = 1;
  for (let k = 2; k <= n; k++) result *= k;
  return result;
}

// ── Parser / evaluator (recursive descent, evaluates as it parses) ──────────
//
//   expr    := term (('+' | '-') term)*
//   term    := unary (('*' | '/') unary | <implicit> power)*
//   unary   := ('+' | '-') unary | power
//   power   := postfix ('^' unary)?          right-associative via unary → power
//   postfix := atom ('!' | '%')*
//   atom    := number | constant | func '(' expr ')' | '√' operand | '(' expr ')'
//
// '√' without parens takes the next postfix-level operand (√9! = √(9!)), or a
// signed one (√-4 → DOMAIN).

function parse(tokens, ctx, srcLength) {
  let i = 0;
  const peek = () => tokens[i];
  const isOp = (tok, value) => tok && tok.type === "op" && tok.value === value;
  const endPos = () => (i < tokens.length ? tokens[i].pos : srcLength);

  const startsOperand = (tok) =>
    tok && (tok.type === "num" || tok.type === "name" || isOp(tok, "(") || isOp(tok, "√"));

  function expr() {
    let left = term();
    for (;;) {
      const tok = peek();
      if (isOp(tok, "+")) {
        i++;
        left = finite(left + term(), tok.pos);
      } else if (isOp(tok, "-")) {
        i++;
        left = finite(left - term(), tok.pos);
      } else {
        return left;
      }
    }
  }

  function term() {
    let left = unary();
    for (;;) {
      const tok = peek();
      if (isOp(tok, "*")) {
        i++;
        left = finite(left * unary(), tok.pos);
      } else if (isOp(tok, "/")) {
        i++;
        const right = unary();
        if (right === 0) fail("DIV_BY_ZERO", "Division by zero", tok.pos);
        left = finite(left / right, tok.pos);
      } else if (startsOperand(tok)) {
        left = finite(left * power(), tok.pos);
      } else {
        return left;
      }
    }
  }

  function unary() {
    const tok = peek();
    if (isOp(tok, "-")) {
      i++;
      return -unary();
    }
    if (isOp(tok, "+")) {
      i++;
      return unary();
    }
    return power();
  }

  function power() {
    const base = postfix();
    const tok = peek();
    if (isOp(tok, "^")) {
      i++;
      return finite(Math.pow(base, unary()), tok.pos);
    }
    return base;
  }

  function postfix() {
    let value = atom();
    for (;;) {
      const tok = peek();
      if (isOp(tok, "!")) {
        i++;
        value = factorial(value, tok.pos);
      } else if (isOp(tok, "%")) {
        i++;
        value = value / 100;
      } else {
        return value;
      }
    }
  }

  // Parenthesised body; a missing ")" at end of input is auto-closed.
  function group() {
    if (isOp(peek(), ")")) fail("SYNTAX", "Missing operand", peek().pos);
    const value = expr();
    const tok = peek();
    if (isOp(tok, ")")) i++;
    else if (tok) fail("SYNTAX", "Expected )", tok.pos);
    return value;
  }

  function atom() {
    const tok = peek();
    if (!tok) fail("SYNTAX", "Missing operand", srcLength);
    if (tok.type === "num") {
      i++;
      return tok.value;
    }
    if (isOp(tok, "(")) {
      i++;
      return group();
    }
    if (isOp(tok, "√")) {
      i++;
      const next = peek();
      const x = isOp(next, "-") || isOp(next, "+") ? unary() : postfix();
      return FUNCTIONS.sqrt(x, ctx, tok.pos);
    }
    if (tok.type === "name") {
      i++;
      const name = tok.value;
      if (name === "pi") return Math.PI;
      if (name === "e") return Math.E;
      if (name === "ans") return ctx.ans;
      const fn = FUNCTIONS[name];
      if (!fn) fail("UNKNOWN_NAME", `Unknown name "${name}"`, tok.pos);
      if (!isOp(peek(), "(")) fail("SYNTAX", `Expected ( after ${name}`, endPos());
      i++;
      return finite(fn(group(), ctx, tok.pos), tok.pos);
    }
    fail("SYNTAX", `Unexpected "${tok.value}"`, tok.pos);
  }

  const value = expr();
  if (i < tokens.length) fail("SYNTAX", `Unexpected "${tokens[i].value}"`, tokens[i].pos);
  return value;
}

// ── Public API ───────────────────────────────────────────────────────────────

export function evaluate(expr, options = {}) {
  const ctx = {
    angleMode: options.angleMode === "deg" ? "deg" : "rad",
    ans: Number.isFinite(options.ans) ? options.ans : 0,
  };
  try {
    if (typeof expr !== "string" || expr.trim() === "") {
      fail("EMPTY", "Empty expression", 0);
    }
    const tokens = tokenize(expr);
    const value = finite(parse(tokens, ctx, expr.length), expr.length);
    const clean = value === 0 ? 0 : value; // no -0
    return { ok: true, value: clean, text: format(clean) };
  } catch (err) {
    if (err instanceof EvalError) {
      const error = { code: err.code, message: err.message };
      if (err.position !== undefined) error.position = err.position;
      return { ok: false, error };
    }
    if (err instanceof RangeError) {
      // Deeply nested input blew the call stack.
      return { ok: false, error: { code: "SYNTAX", message: "Expression too complex" } };
    }
    throw err;
  }
}

export function format(n, options = {}) {
  const precision = options.precision ?? 12;
  if (Number.isNaN(n)) return "Error";
  if (n === Infinity) return "Infinity";
  if (n === -Infinity) return "-Infinity";
  if (n === 0) return "0";

  const r = Number(n.toPrecision(precision));
  if (r === 0) return "0";
  const abs = Math.abs(r);
  if (abs < 1e-9 || abs >= 1e15) {
    return r.toExponential(precision - 1).replace(/\.?0+e/, "e");
  }
  if (abs >= 1) return String(r);
  // Below 1e-6 String() switches to exponent form, so write the decimals out.
  const exponent = Number(r.toExponential().split("e")[1]);
  return r.toFixed(precision - 1 - exponent).replace(/\.?0+$/, "");
}

export function createCalculator(options = {}) {
  const maxHistory = options.maxHistory ?? 100;
  let ans = 0;
  let memory = 0;
  let history = [];

  return {
    angleMode: options.angleMode ?? "deg",
    get ans() {
      return ans;
    },
    get memory() {
      return memory;
    },
    get history() {
      return history;
    },

    run(expr) {
      const result = evaluate(expr, { angleMode: this.angleMode, ans });
      if (!result.ok && result.error.code === "EMPTY") return result;
      if (result.ok) ans = result.value;
      history = [
        ...history,
        {
          expr,
          result: result.ok ? result.text : result.error.message,
          ok: result.ok,
        },
      ].slice(-maxHistory);
      return result;
    },

    memoryAdd(value) {
      memory += value;
    },
    memorySubtract(value) {
      memory -= value;
    },
    memoryStore(value) {
      memory = value;
    },
    memoryRecall() {
      return memory;
    },
    memoryClear() {
      memory = 0;
    },

    clearHistory() {
      history = [];
    },
  };
}
