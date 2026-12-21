import React, { useState } from "react";
import { NodeProps } from "reactflow";
import { MLModelInferenceNodeData } from "../../types/nodes";
import { getNodeColor } from "../../utils/nodeColors";
import { MLModelInferenceDialog } from "../../nodeDialogs/MLModelInferenceDialog";
import BaseNodeContainer from "../BaseNodeContainer";
import nodeRegistry from "../../registry/nodeRegistry";
import { NodeContentRow } from "../nodeContent";
import { useQuery } from "@tanstack/react-query";
import { useFeatureFlagVisible } from "@/components/featureFlag";
import { FeatureFlags } from "@/config/featureFlags";
import { modelVersionsQuery } from "@/views/MLModels/helpers/modelVersionsQuery";
import {
  cardVersionText,
  mappedInputsText,
} from "../../nodeDialogs/mlModelInferenceVersion";

export const ML_MODEL_INFERENCE_NODE_TYPE = "mlModelInferenceNode";

const MLModelInferenceNode: React.FC<NodeProps<MLModelInferenceNodeData>> = ({
  id,
  data,
  selected,
}) => {
  const nodeDefinition = nodeRegistry.getNodeType(ML_MODEL_INFERENCE_NODE_TYPE);
  const [isEditDialogOpen, setIsEditDialogOpen] = useState(false);

  const color = getNodeColor(nodeDefinition.category);

  const onUpdate = (updatedData: MLModelInferenceNodeData) => {
    if (data.updateNodeData) {
      const dataToUpdate: Partial<MLModelInferenceNodeData> = {
        ...data,
        ...updatedData,
      };

      data.updateNodeData(id, dataToUpdate);
    }
  };

  // The version the node uses and its mapped inputs, with the ML redesign.
  // A pinned node shows its version with the switch off too.
  const showVersions =
    useFeatureFlagVisible(FeatureFlags.WORKFLOW.ML_REDESIGN) ||
    !!data.modelVersionId;
  const { data: versions } = useQuery({
    ...modelVersionsQuery(data.modelId || undefined),
    enabled: showVersions && !!data.modelId,
  });

  const nodeContent: NodeContentRow[] = showVersions
    ? [
        {
          label: "Model",
          value: data.modelName,
          placeholder: "None selected",
        },
        {
          label: "Version",
          value: data.modelId
            ? cardVersionText(
                data.modelVersionId,
                data.modelVersionNumber,
                versions
              )
            : "",
          placeholder: "Select a model first",
        },
        {
          label: "Inputs",
          value: mappedInputsText(data.inferenceInputs),
          placeholder: "None mapped",
        },
      ]
    : [
        {
          label: "Model",
          value: data.modelName,
          placeholder: "None selected",
        },
        {
          label: "Target",
          value: "",
        },
        {
          label: "Features",
          value: "",
        },
      ];

  return (
    <>
      <BaseNodeContainer
        id={id}
        data={data}
        selected={selected}
        iconName="brain"
        title={data.modelName || data.name || "ML Model"}
        subtitle="Run ML model inference"
        color={color}
        nodeType="mlModelInferenceNode"
        nodeContent={nodeContent}
        onSettings={() => setIsEditDialogOpen(true)}
      />

      {/* Edit Dialog */}
      <MLModelInferenceDialog
        isOpen={isEditDialogOpen}
        onClose={() => setIsEditDialogOpen(false)}
        data={data}
        onUpdate={onUpdate}
        nodeId={id}
        nodeType={ML_MODEL_INFERENCE_NODE_TYPE}
      />
    </>
  );
};

export default React.memo(MLModelInferenceNode);
