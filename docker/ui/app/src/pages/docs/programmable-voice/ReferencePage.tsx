/**
 * The API reference, rendered from the API's own OpenAPI document
 * (`/api/v2/openapi.json`, public) with the docs area's components. Nothing
 * here is written by hand: a route or a field added to the API appears on the
 * next load.
 */

import { useQuery } from '@tanstack/react-query';
import { P, IC } from '../components/text';
import { DOCS, methodPill, endpointPath, paragraph } from '../styles';
import type { HttpMethod } from '../types';
import { Section, DataTable, DocLink } from './blocks';
import {
  OPENAPI_URL,
  fetchApiDocument,
  typeParts,
  constraints,
  type ApiDocument,
  type NamedSchema,
  type Operation,
  type OperationMethod,
  type SchemaNode,
} from './openapi';
import { link, subTitle, tabButton } from './styles';
import { GUIDE_ACCENTS } from '../guides/registry';

const ACCENT = GUIDE_ACCENTS.programmableVoice;

const METHOD_LABEL: Record<OperationMethod, HttpMethod> = {
  get: 'GET',
  post: 'POST',
  put: 'PUT',
  patch: 'PATCH',
  delete: 'DELETE',
};

function schemaAnchor(name: string): string {
  return `schema-${name}`;
}

function TypeView({ schema }: { schema: SchemaNode }) {
  return (
    <code style={{ fontSize: '0.78rem', color: DOCS.code.literal, overflowWrap: 'anywhere' }}>
      {typeParts(schema).map((part, i) =>
        part.ref ? (
          <a key={i} href={`#${schemaAnchor(part.ref)}`} style={link}>
            {part.text}
          </a>
        ) : (
          <span key={i}>{part.text}</span>
        ),
      )}
    </code>
  );
}

function notes(schema: SchemaNode, description?: string): string {
  return [description ?? schema.description, constraints(schema)].filter(Boolean).join(' ');
}

function OperationBlock({ operation }: { operation: Operation }) {
  const method = METHOD_LABEL[operation.method];
  return (
    <article aria-labelledby={operation.id} style={{ marginTop: 26 }}>
      <h3 id={operation.id} style={{ ...subTitle, marginTop: 0, display: 'flex', flexWrap: 'wrap', gap: 10 }}>
        <span style={methodPill(method)}>{method}</span>
        <code style={endpointPath}>{operation.path}</code>
      </h3>
      <p style={{ ...paragraph, color: DOCS.text }}>{operation.summary}</p>
      {operation.description && <p style={{ ...paragraph, whiteSpace: 'pre-line' }}>{operation.description}</p>}

      {operation.parameters.length > 0 && (
        <DataTable
          caption={`Parameters of ${method} ${operation.path}`}
          columns={['Parameter', 'In', 'Type', 'Notes']}
          rows={operation.parameters.map((p) => [
            p.name,
            p.location,
            <TypeView key="t" schema={p.schema} />,
            [p.required ? 'Required.' : '', notes(p.schema, p.description)].filter(Boolean).join(' '),
          ])}
        />
      )}

      {operation.requestBody && (
        <P>
          Request body: <TypeView schema={operation.requestBody} />
        </P>
      )}

      <DataTable
        caption={`Responses of ${method} ${operation.path}`}
        columns={['Status', 'Body', 'Meaning']}
        rows={operation.responses.map((r) => [
          r.status,
          r.schema ? <TypeView key="t" schema={r.schema} /> : 'none',
          r.description,
        ])}
      />
    </article>
  );
}

function SchemaBlock({ named }: { named: NamedSchema }) {
  const { name, schema } = named;
  return (
    <article aria-labelledby={schemaAnchor(name)} style={{ marginTop: 26 }}>
      <h3 id={schemaAnchor(name)} style={{ ...subTitle, marginTop: 0 }}>
        {name}
      </h3>
      {schema.description && <p style={{ ...paragraph, whiteSpace: 'pre-line' }}>{schema.description}</p>}
      {schema.properties && schema.properties.length > 0 ? (
        <DataTable
          caption={`Fields of ${name}`}
          columns={['Field', 'Type', 'Required', 'Notes']}
          rows={schema.properties.map((property) => [
            property.name,
            <TypeView key="t" schema={property.schema} />,
            property.required ? 'yes' : 'no',
            notes(property.schema),
          ])}
        />
      ) : (
        <P>
          <TypeView schema={schema} />
        </P>
      )}
    </article>
  );
}

function Loaded({ document }: { document: ApiDocument }) {
  return (
    <>
      <Section id="contents" title={`${document.title} ${document.version}`.trim()}>
        <P>
          This page is generated from <IC>{OPENAPI_URL}</IC>, the document the API publishes about itself. For
          behaviour the document cannot express (the order of checks, sharp edges, what a call does), see the{' '}
          <DocLink to="api">API</DocLink> page.
        </P>
        <ul style={{ margin: 0, paddingLeft: 20, fontSize: '0.88rem', lineHeight: 1.9 }}>
          {document.groups.map((group) => (
            <li key={group.tag}>
              <a href={`#group-${group.tag.replace(/\s+/g, '-')}`} style={link}>
                {group.tag}
              </a>{' '}
              <span style={{ color: DOCS.textMuted }}>
                ({group.operations.length} {group.operations.length === 1 ? 'route' : 'routes'})
              </span>
            </li>
          ))}
          <li>
            <a href="#schemas" style={link}>
              Schemas
            </a>
          </li>
        </ul>
      </Section>

      {document.groups.map((group) => (
        <Section key={group.tag} id={`group-${group.tag.replace(/\s+/g, '-')}`} title={group.tag}>
          {group.operations.map((operation) => (
            <OperationBlock key={operation.id} operation={operation} />
          ))}
        </Section>
      ))}

      <Section id="schemas" title="Schemas">
        <P>
          The request and response bodies. A field marked not required may be left out of a request; in a
          response it may be <IC>null</IC>.
        </P>
        {document.schemas.map((named) => (
          <SchemaBlock key={named.name} named={named} />
        ))}
      </Section>
    </>
  );
}

export function ReferencePage() {
  const { data, isPending, isError, error, refetch, isFetching } = useQuery({
    queryKey: ['docs', 'pv-openapi'],
    queryFn: fetchApiDocument,
    staleTime: 5 * 60_000,
    retry: 1,
  });

  if (isPending) {
    return (
      <Section id="reference" title="API reference">
        <p role="status" style={paragraph}>
          Loading the API reference…
        </p>
      </Section>
    );
  }

  if (isError || !data) {
    return (
      <Section id="reference" title="API reference">
        <div role="alert">
          <P>{error instanceof Error ? error.message : 'The API reference could not be loaded.'}</P>
        </div>
        <P>
          The hand-written <DocLink to="api">API</DocLink> page lists every route and field and does not depend on
          this document. The raw document is at <IC>{OPENAPI_URL}</IC>.
        </P>
        <button type="button" onClick={() => void refetch()} disabled={isFetching} style={tabButton(true, ACCENT)}>
          {isFetching ? 'Loading…' : 'Try again'}
        </button>
      </Section>
    );
  }

  if (data.groups.length === 0) {
    return (
      <Section id="reference" title="API reference">
        <P>The API published a document with no routes. See the <DocLink to="api">API</DocLink> page.</P>
      </Section>
    );
  }

  return <Loaded document={data} />;
}
