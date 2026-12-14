import { ConfigurationActions } from './configuration.ts';
import { DatasourceActions } from './datasource.ts';
import { HttpClient } from './http.ts';
import type { SurfboardOptions } from './types.ts';

export class Surfboard {
  readonly datasource: DatasourceActions;
  readonly configuration: ConfigurationActions;

  constructor(options: SurfboardOptions) {
    if (!options?.baseUrl) throw new TypeError('Surfboard: baseUrl is required');
    const http = new HttpClient(options.baseUrl, options.headers, options.fetch);
    this.datasource = new DatasourceActions(http);
    this.configuration = new ConfigurationActions(http);
  }
}
