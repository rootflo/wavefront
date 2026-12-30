import { Button } from '@wavefront/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@wavefront/ui/dialog';
import { Form, FormControl, FormField, FormItem, FormLabel, FormMessage } from '@wavefront/ui/form';
import { Input } from '@wavefront/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@wavefront/ui/select';
import { useCreateConfiguration, useGetNamespaces, useNamespace } from '@app/hooks';
import { zodResolver } from '@hookform/resolvers/zod';
import { popupCodeMirrorExtensions } from '@app/lib/code-mirror';
import { langs } from '@uiw/codemirror-extensions-langs';
import CodeEditor from '@app/components/CodeEditor';
import React, { useEffect } from 'react';
import { useForm } from 'react-hook-form';
import { z } from 'zod';

const createConfigurationSchema = z.object({
  namespace: z.string().min(1, 'Namespace is required'),
  key: z.string().trim().min(1, 'Key is required'),
  description: z.string().optional(),
  // Validated here rather than server-side so the editor can point at the
  // problem while the document is still in front of the user.
  value: z
    .string()
    .min(1, 'Value is required')
    .refine((raw) => {
      try {
        JSON.parse(raw);
        return true;
      } catch {
        return false;
      }
    }, 'Value must be valid JSON'),
});

type CreateConfigurationInput = z.infer<typeof createConfigurationSchema>;

const defaultValue = `{
  "enabled": true,
  "limits": {
    "daily": 5000
  }
}`;

interface CreateConfigurationDialogProps {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  appId: string;
}

const CreateConfigurationDialog: React.FC<CreateConfigurationDialogProps> = ({ isOpen, onOpenChange, appId }) => {
  const createConfiguration = useCreateConfiguration(appId);
  // A dropdown rather than a text field: the server rejects a namespace that
  // does not exist, so offering only real ones turns a 400 into an impossible
  // choice.
  const { data: namespaces = [] } = useGetNamespaces(appId);
  const { picked } = useNamespace();
  const initialNamespace = picked ?? '';

  const form = useForm<CreateConfigurationInput>({
    resolver: zodResolver(createConfigurationSchema),
    defaultValues: {
      namespace: initialNamespace,
      key: '',
      description: '',
      value: defaultValue,
    },
  });

  useEffect(() => {
    if (!isOpen) {
      form.reset({
        namespace: initialNamespace,
        key: '',
        description: '',
        value: defaultValue,
      });
    }
  }, [isOpen, form, initialNamespace]);

  const onSubmit = (data: CreateConfigurationInput) => {
    createConfiguration.mutate(
      {
        namespace: data.namespace,
        key: data.key.trim(),
        value: JSON.parse(data.value),
        description: data.description?.trim() || undefined,
      },
      { onSuccess: () => onOpenChange(false) }
    );
  };

  if (!appId) {
    return null;
  }

  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] max-w-4xl min-w-0 overflow-y-auto lg:max-w-4xl">
        <DialogHeader>
          <DialogTitle>Create New Configuration</DialogTitle>
          <DialogDescription>Static reference data workflows read at runtime</DialogDescription>
        </DialogHeader>

        <Form {...form}>
          <form onSubmit={form.handleSubmit(onSubmit)} className="space-y-6">
            <div className="grid grid-cols-1 gap-6 sm:grid-cols-3">
              <FormField
                control={form.control}
                name="namespace"
                render={({ field }) => (
                  <FormItem>
                    <FormLabel>
                      Namespace<span className="text-red-500">*</span>
                    </FormLabel>
                    <Select onValueChange={field.onChange} value={field.value} disabled={!!picked}>
                      <FormControl>
                        <SelectTrigger>
                          <SelectValue placeholder="Select namespace" />
                        </SelectTrigger>
                      </FormControl>
                      <SelectContent>
                        {namespaces.map((namespace) => (
                          <SelectItem key={namespace.name} value={namespace.name}>
                            {namespace.name}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                    <FormMessage />
                  </FormItem>
                )}
              />

              <FormField
                control={form.control}
                name="key"
                render={({ field }) => (
                  <FormItem>
                    <FormLabel>
                      Key<span className="text-red-500">*</span>
                    </FormLabel>
                    <FormControl>
                      <Input placeholder="e.g. thresholds" {...field} />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />

              <FormField
                control={form.control}
                name="description"
                render={({ field }) => (
                  <FormItem>
                    <FormLabel>Description</FormLabel>
                    <FormControl>
                      <Input placeholder="Optional" {...field} />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />
            </div>

            <FormField
              control={form.control}
              name="value"
              render={({ field }) => (
                <FormItem>
                  <FormLabel>
                    Value<span className="text-red-500">*</span>
                  </FormLabel>
                  <FormControl>
                    <div className="w-full min-w-0">
                      <CodeEditor
                        value={field.value}
                        onChange={field.onChange}
                        height="400px"
                        width="100%"
                        maxWidth="100%"
                        className="w-full min-w-0"
                        extensions={[langs.json(), ...popupCodeMirrorExtensions]}
                        placeholder="Enter the configuration document as JSON..."
                      />
                    </div>
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )}
            />

            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button type="submit" loading={createConfiguration.isPending}>
                Create Configuration
              </Button>
            </DialogFooter>
          </form>
        </Form>
      </DialogContent>
    </Dialog>
  );
};

export default CreateConfigurationDialog;
