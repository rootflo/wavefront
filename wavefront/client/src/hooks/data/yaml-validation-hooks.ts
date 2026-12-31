import { useMutation } from '@tanstack/react-query';
import floConsoleService from '@app/api';
import { YamlValidationResponse, YamlValidationResult } from '@app/types/yaml-validation';

export interface ValidateYamlVariables {
  yamlContent: string;
}

const unwrapResult = (response: YamlValidationResponse): YamlValidationResult => {
  const result = response.data.data?.data;
  if (!result) {
    throw new Error('Validation response was empty');
  }
  return result;
};

/**
 * Hook for validating agent YAML against the server without saving it.
 * Resolves to `{ valid, errors: [{ path, message }] }`; invalid YAML is a result,
 * not an error, so no notification is raised here.
 */
export const useValidateAgentYaml = (namespace?: string) =>
  useMutation<YamlValidationResult, Error, ValidateYamlVariables>({
    mutationFn: async ({ yamlContent }) => {
      const service = floConsoleService.in(namespace).yamlValidationService;
      return unwrapResult(await service.validateAgentYaml(yamlContent));
    },
  });

/**
 * Hook for validating workflow YAML against the server without saving it.
 * Resolves to `{ valid, errors: [{ path, message }] }`; invalid YAML is a result,
 * not an error, so no notification is raised here.
 */
export const useValidateWorkflowYaml = (namespace?: string) =>
  useMutation<YamlValidationResult, Error, ValidateYamlVariables>({
    mutationFn: async ({ yamlContent }) => {
      const service = floConsoleService.in(namespace).yamlValidationService;
      return unwrapResult(await service.validateWorkflowYaml(yamlContent));
    },
  });
