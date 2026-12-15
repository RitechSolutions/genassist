import React from "react";
import { useFeatureFlagVisible } from "@/components/featureFlag";
import { FeatureFlags } from "@/config/featureFlags";
import { TrainModelDialogLegacy } from "./TrainModelDialogLegacy";
import { TrainModelDialogProps, TrainModelSectionsDialog } from "./TrainModelSectionsDialog";

/** The five-section dialog (3.15) when workflow.mlRedesign is on, else the dialog before it. */
export const TrainModelDialog: React.FC<TrainModelDialogProps> = (props) =>
  useFeatureFlagVisible(FeatureFlags.WORKFLOW.ML_REDESIGN) ? (
    <TrainModelSectionsDialog {...props} />
  ) : (
    <TrainModelDialogLegacy {...props} />
  );
