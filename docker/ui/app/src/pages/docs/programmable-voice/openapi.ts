/**
 * Reading the API's OpenAPI document (`GET /api/v2/openapi.json`, public) for
 * the Reference page.
 *
 * The document comes from the network, so nothing about it is assumed: it is
 * read as `unknown` and every value is checked before use. Only the parts the
 * page shows are modelled.
 */

export const OPENAPI_URL = '/api/v2/openapi.json';

const METHODS = ['get', 'post', 'put', 'patch', 'delete'] as const;
export type OperationMethod = (typeof METHODS)[number];

type Json = Record<string, unknown>;

/** A JSON Schema node, as far as the page reads it. */
export interface SchemaNode {
  ref?: string;
  type?: string;
  format?: string;
  enumValues?: string[];
  constValue?: string;
  items?: SchemaNode;
  anyOf?: SchemaNode[];
  properties?: { name: string; schema: SchemaNode; required: boolean }[];
  description?: string;
  defaultValue?: string;
  minimum?: number;
  maximum?: number;
  minLength?: number;
  maxLength?: number;
}

export interface OperationParameter {
  name: string;
  location: string;
  required: boolean;
  schema: SchemaNode;
  description?: string;
}

export interface OperationResponse {
  status: string;
  description: string;
  schema?: SchemaNode;
}

export interface Operation {
  id: string;
  method: OperationMethod;
  path: string;
  tag: string;
  summary: string;
  description?: string;
  parameters: OperationParameter[];
  requestBody?: SchemaNode;
  responses: OperationResponse[];
}

export interface NamedSchema {
  name: string;
  schema: SchemaNode;
}

export interface ApiDocument {
  title: string;
  version: string;
  /** Operations grouped by tag, in document order. */
  groups: { tag: string; operations: Operation[] }[];
  schemas: NamedSchema[];
}

function isObject(value: unknown): value is Json {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function text(value: unknown): string | undefined {
  return typeof value === 'string' && value !== '' ? value : undefined;
}

function count(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

function literal(value: unknown): string | undefined {
  if (value === undefined) return undefined;
  if (typeof value === 'string') return value;
  return JSON.stringify(value);
}

function refName(ref: unknown): string | undefined {
  const value = text(ref);
  return value?.startsWith('#/components/schemas/') ? value.slice('#/components/schemas/'.length) : undefined;
}

function readSchema(raw: unknown): SchemaNode {
  if (!isObject(raw)) return {};
  const required = Array.isArray(raw.required) ? raw.required.filter((r) => typeof r === 'string') : [];
  const alternatives = Array.isArray(raw.anyOf) ? raw.anyOf : Array.isArray(raw.oneOf) ? raw.oneOf : undefined;
  return {
    ref: refName(raw.$ref),
    type: text(raw.type),
    format: text(raw.format),
    enumValues: Array.isArray(raw.enum) ? raw.enum.map((v) => String(v)) : undefined,
    constValue: literal(raw.const),
    items: raw.items === undefined ? undefined : readSchema(raw.items),
    anyOf: alternatives?.map(readSchema),
    properties: isObject(raw.properties)
      ? Object.entries(raw.properties).map(([name, schema]) => ({
          name,
          schema: readSchema(schema),
          required: required.includes(name),
        }))
      : undefined,
    description: text(raw.description),
    defaultValue: literal(raw.default),
    minimum: count(raw.minimum),
    maximum: count(raw.maximum),
    minLength: count(raw.minLength),
    maxLength: count(raw.maxLength),
  };
}

function jsonSchemaOf(content: unknown): SchemaNode | undefined {
  if (!isObject(content)) return undefined;
  const json = content['application/json'];
  return isObject(json) && json.schema !== undefined ? readSchema(json.schema) : undefined;
}

function readOperation(method: OperationMethod, path: string, raw: Json): Operation {
  const tags = Array.isArray(raw.tags) ? raw.tags : [];
  const parameters = Array.isArray(raw.parameters) ? raw.parameters.filter(isObject) : [];
  const responses = isObject(raw.responses) ? raw.responses : {};
  return {
    id: `${method}-${path}`.replace(/[^a-zA-Z0-9]+/g, '-').replace(/-+$/, ''),
    method,
    path,
    tag: text(tags[0]) ?? 'Other',
    summary: text(raw.summary) ?? '',
    description: text(raw.description),
    parameters: parameters.map((p) => ({
      name: text(p.name) ?? '',
      location: text(p.in) ?? '',
      required: p.required === true,
      schema: readSchema(p.schema),
      description: text(p.description),
    })),
    requestBody: isObject(raw.requestBody) ? jsonSchemaOf(raw.requestBody.content) : undefined,
    responses: Object.entries(responses)
      .filter((entry): entry is [string, Json] => isObject(entry[1]))
      .map(([status, response]) => ({
        status,
        description: text(response.description) ?? '',
        schema: jsonSchemaOf(response.content),
      })),
  };
}

/** The document as the page shows it. Throws when it is not an OpenAPI document. */
export function parseApiDocument(raw: unknown): ApiDocument {
  if (!isObject(raw) || !isObject(raw.paths)) {
    throw new Error('The API reference could not be read.');
  }
  const info = isObject(raw.info) ? raw.info : {};
  const groups: ApiDocument['groups'] = [];
  for (const [path, item] of Object.entries(raw.paths)) {
    if (!isObject(item)) continue;
    for (const method of METHODS) {
      const operation = item[method];
      if (!isObject(operation)) continue;
      const read = readOperation(method, path, operation);
      const group = groups.find((g) => g.tag === read.tag);
      if (group) group.operations.push(read);
      else groups.push({ tag: read.tag, operations: [read] });
    }
  }
  const components = isObject(raw.components) && isObject(raw.components.schemas) ? raw.components.schemas : {};
  return {
    title: text(info.title) ?? 'API reference',
    version: text(info.version) ?? '',
    groups,
    schemas: Object.entries(components).map(([name, schema]) => ({ name, schema: readSchema(schema) })),
  };
}

export async function fetchApiDocument(): Promise<ApiDocument> {
  const response = await fetch(OPENAPI_URL, { headers: { Accept: 'application/json' } });
  if (!response.ok) {
    throw new Error(`The API reference could not be loaded (HTTP ${response.status}).`);
  }
  const body: unknown = await response.json();
  return parseApiDocument(body);
}

/** One part of a type as the page prints it; `ref` parts link to their schema. */
export interface TypePart {
  text: string;
  ref?: string;
}

/** A schema's type in words: `string`, `integer | null`, `Call[]`, `"GET" | "POST"`. */
export function typeParts(schema: SchemaNode): TypePart[] {
  if (schema.ref) return [{ text: schema.ref, ref: schema.ref }];
  if (schema.anyOf && schema.anyOf.length > 0) {
    return schema.anyOf.flatMap((option, i) => (i === 0 ? typeParts(option) : [{ text: ' | ' }, ...typeParts(option)]));
  }
  if (schema.constValue !== undefined) return [{ text: JSON.stringify(schema.constValue) }];
  if (schema.enumValues) return [{ text: schema.enumValues.map((v) => JSON.stringify(v)).join(' | ') }];
  if (schema.type === 'array') {
    const items = schema.items ?? {};
    const inner = typeParts(items);
    const compound = inner.length > 1 || (items.enumValues?.length ?? 0) > 1;
    return compound ? [{ text: '(' }, ...inner, { text: ')[]' }] : [...inner, { text: '[]' }];
  }
  if (schema.type === 'string' && schema.format === 'date-time') return [{ text: 'time' }];
  return [{ text: schema.type ?? 'any' }];
}

/** The constraints of a schema, in words: `5 to 120, default 60`. */
export function constraints(schema: SchemaNode): string {
  const own = schema.anyOf?.find((option) => option.type !== 'null') ?? schema;
  const parts: string[] = [];
  if (own.minimum !== undefined && own.maximum !== undefined) parts.push(`${own.minimum} to ${own.maximum}`);
  else if (own.minimum !== undefined) parts.push(`at least ${own.minimum}`);
  else if (own.maximum !== undefined) parts.push(`at most ${own.maximum}`);
  if (own.minLength !== undefined && own.maxLength !== undefined) {
    parts.push(`${own.minLength} to ${own.maxLength} characters`);
  } else if (own.maxLength !== undefined) {
    parts.push(`up to ${own.maxLength} characters`);
  }
  if (schema.defaultValue !== undefined) parts.push(`default ${schema.defaultValue}`);
  return parts.join(', ');
}
