// Error type for every user-facing failure in the engine: bad syntax,
// unknown names, domain errors. `position` is the character offset in the
// input where the problem was found, or -1 when it doesn't apply.
export class CalcError extends Error {
  constructor(message, position = -1) {
    super(message);
    this.name = 'CalcError';
    this.position = position;
  }
}
