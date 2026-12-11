// Tokenizer and Pratt parser. Produces a small AST:
//
//   { type: 'num',     value }
//   { type: 'var',     name }
//   { type: 'unary',   op: '-' | '+' | 'sqrt', arg }
//   { type: 'postfix', op: '!' | '%', arg }
//   { type: 'binary',  op: '+' | '-' | '*' | '/' | '^' | 'mod', left, right }
//   { type: 'call',    name, args }
//   { type: 'assign',  name, value }        (top level only)
//
// Every node also carries `pos`, the offset of its first character.

import { CalcError } from './errors.js';

// Unicode keys a calculator UI is likely to send.
const ALIASES = { '×': '*', '·': '*', '÷': '/', '−': '-', '–': '-' };

const SYMBOLS = new Set(['+', '-', '*', '/', '^', '!', '%', '(', ')', ',', '=', '√']);

export function tokenize(src) {
  const tokens = [];
  let i = 0;
  while (i < src.length) {
    let ch = ALIASES[src[i]] ?? src[i];
    if (/\s/.test(ch)) {
      i++;
      continue;
    }
    const start = i;
    if (/[0-9.]/.test(ch)) {
      const m = /^(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?/.exec(src.slice(i));
      if (!m) throw new CalcError(`Invalid number`, start);
      i += m[0].length;
      if (src[i] === '.') throw new CalcError(`Invalid number`, start);
      tokens.push({ type: 'num', value: Number(m[0]), pos: start });
      continue;
    }
    if (ch === 'π') {
      tokens.push({ type: 'ident', value: 'pi', pos: start });
      i++;
      continue;
    }
    if (/[A-Za-z_]/.test(ch)) {
      const m = /^[A-Za-z_][A-Za-z0-9_]*/.exec(src.slice(i));
      i += m[0].length;
      const name = m[0];
      tokens.push(name === 'mod'
        ? { type: 'op', value: 'mod', pos: start }
        : { type: 'ident', value: name, pos: start });
      continue;
    }
    if (ch === '*' && src[i + 1] === '*') {
      tokens.push({ type: 'op', value: '^', pos: start });
      i += 2;
      continue;
    }
    if (SYMBOLS.has(ch)) {
      tokens.push({ type: 'op', value: ch, pos: start });
      i++;
      continue;
    }
    throw new CalcError(`Unexpected character "${src[i]}"`, start);
  }
  tokens.push({ type: 'eof', value: null, pos: src.length });
  return tokens;
}

// Binding powers. Unary minus sits below ^ so that -2^2 = -4.
const BP = {
  '+': 10, '-': 10,
  '*': 20, '/': 20, mod: 20,
  unary: 30,
  '^': 40,
  postfix: 50,
};

export function parse(src) {
  const tokens = tokenize(src);
  let idx = 0;
  const peek = () => tokens[idx];
  const next = () => tokens[idx++];
  const isOp = (tok, v) => tok.type === 'op' && tok.value === v;

  function expect(v) {
    const tok = next();
    if (!isOp(tok, v)) {
      throw new CalcError(
        tok.type === 'eof' ? `Missing "${v}"` : `Expected "${v}"`,
        tok.pos,
      );
    }
    return tok;
  }

  // Tokens that can start an operand directly after another operand,
  // meaning an implicit "*": 2pi, 3(4), (1)(2), 2√3, x y.
  function startsImplicitOperand(tok) {
    return tok.type === 'ident' || tok.type === 'num' || isOp(tok, '(') || isOp(tok, '√');
  }

  function nud(tok) {
    if (tok.type === 'num') return { type: 'num', value: tok.value, pos: tok.pos };
    if (tok.type === 'ident') {
      if (isOp(peek(), '(')) {
        next();
        const args = [];
        if (!isOp(peek(), ')')) {
          do args.push(expr(0)); while (isOp(peek(), ',') && next());
        }
        expect(')');
        return { type: 'call', name: tok.value, args, pos: tok.pos };
      }
      return { type: 'var', name: tok.value, pos: tok.pos };
    }
    if (tok.type === 'op') {
      switch (tok.value) {
        case '(': {
          const inner = expr(0);
          expect(')');
          return inner;
        }
        case '-':
        case '+':
          return { type: 'unary', op: tok.value, arg: expr(BP.unary), pos: tok.pos };
        case '√':
          return { type: 'unary', op: 'sqrt', arg: expr(BP.unary), pos: tok.pos };
      }
    }
    if (tok.type === 'eof') throw new CalcError('Incomplete expression', tok.pos);
    throw new CalcError(`Unexpected "${tok.value}"`, tok.pos);
  }

  function expr(rbp) {
    let left = nud(next());
    for (;;) {
      const tok = peek();
      if (tok.type === 'op' && (tok.value === '!' || tok.value === '%')) {
        if (BP.postfix <= rbp) break;
        next();
        left = { type: 'postfix', op: tok.value, arg: left, pos: left.pos };
        continue;
      }
      if (tok.type === 'op' && tok.value in BP && tok.value !== 'unary' && tok.value !== 'postfix') {
        const bp = BP[tok.value];
        if (bp <= rbp) break;
        next();
        // ^ is right-associative: parse its right side one notch lower.
        const right = expr(tok.value === '^' ? bp - 1 : bp);
        left = { type: 'binary', op: tok.value, left, right, pos: left.pos };
        continue;
      }
      // A number directly after a number ("2 3") is almost always a typo.
      if (startsImplicitOperand(tok) && !(tok.type === 'num' && left.type === 'num')) {
        if (BP['*'] <= rbp) break;
        const right = expr(BP['*']);
        left = { type: 'binary', op: '*', left, right, pos: left.pos };
        continue;
      }
      break;
    }
    return left;
  }

  if (peek().type === 'eof') throw new CalcError('Empty expression', 0);

  let ast;
  if (peek().type === 'ident' && isOp(tokens[idx + 1], '=')) {
    const nameTok = next();
    next();
    ast = { type: 'assign', name: nameTok.value, value: expr(0), pos: nameTok.pos };
  } else {
    ast = expr(0);
  }

  const tail = peek();
  if (tail.type !== 'eof') {
    throw new CalcError(isOp(tail, ')') ? 'Unmatched ")"' : `Unexpected "${tail.value}"`, tail.pos);
  }
  return ast;
}
