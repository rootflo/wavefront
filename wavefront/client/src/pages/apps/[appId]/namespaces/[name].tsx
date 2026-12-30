import PageBreadcrumb from '@app/components/PageBreadcrumb';
import PageTitle from '@app/components/PageTitle';
import { useGetNamespaceList } from '@app/hooks';
import { findNamespace } from '@app/lib/namespace';
import React from 'react';
import { useParams } from 'react-router';
import NamespaceContents from './NamespaceContents';

const NamespaceDetail: React.FC = () => {
  const { app, name: called = '' } = useParams<{ app: string; name: string }>();
  const { data: list } = useGetNamespaceList(app);
  // The address may be from before it was renamed.
  const namespace = findNamespace(list?.namespaces ?? [], called);
  const name = namespace?.name ?? called;

  return (
    <div className="flex h-full min-h-0 w-full flex-col overflow-y-auto p-4 sm:p-8">
      <PageBreadcrumb
        className="shrink-0"
        items={[
          { label: 'Namespaces', to: `/apps/${app}/namespaces` },
          { label: name, to: `/apps/${app}/namespaces/${encodeURIComponent(name)}` },
        ]}
      />
      <div className="mb-5 shrink-0 md:mb-6">
        <PageTitle>{name}</PageTitle>
        {namespace?.description ? (
          <p className="frost-text-muted mt-1 text-[13.5px] md:mt-2 md:text-sm">{namespace.description}</p>
        ) : null}
      </div>

      <NamespaceContents appId={app} name={name} />
    </div>
  );
};

export default NamespaceDetail;
