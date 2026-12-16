/** A floware call failed. `status` is the HTTP status, or 0 when floware could not be reached. */
export class SurfboardError extends Error {
  readonly status: number;
  readonly body: unknown;

  constructor(message: string, status: number, body: unknown = null) {
    super(message);
    this.name = 'SurfboardError';
    this.status = status;
    this.body = body;
  }
}
