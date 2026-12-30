"""
Data mapper node implementation using the BaseNode class.
"""

import logging
from typing import Any, Dict

from app.modules.workflow.utils import execute_python_code, script_error

from ..base_node import BaseNode
from ..node_result import SCRIPT_FAILED, node_failure

logger = logging.getLogger(__name__)


class DataMapperNode(BaseNode):
    """Data mapper node that transforms data between different formats using the BaseNode approach"""

    async def process(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Process a data mapper node with the configured Python script.

        Args:
            config: The resolved configuration for the node

        Returns:
            Dictionary with transformed data or error information
        """
        # Get configuration values (already resolved by BaseNode)
        python_script = config.get("pythonScript", "")
        input_data = self.input_data if self.input_data else {}
        input_data["python_script"] = python_script
        self.set_node_input(input_data)
        if not python_script:
            logger.warning("No Python script configured for data mapper")
            # Return empty result if no script
            return node_failure("No Python script configured for data mapper")

        try:
            # Execute the Python script with resolved params from code_params
            response = await execute_python_code(python_script, params=self.code_params or {})
            failure = script_error(response)
            if failure:
                # Imported here: it loads the ML libraries
                from app.modules.workflow.engine.nodes.ml.training_parquet import script_hint

                failure += script_hint(python_script, self.code_params)
            if failure:
                return node_failure(
                    f"Data mapper script failed: {failure}",
                    code=SCRIPT_FAILED,
                    details={"input": python_script},
                    output=response,
                )

            return response

        except Exception as e:
            error_msg = f"Error processing data mapper: {str(e)}"
            logger.error(error_msg)
            return node_failure(error_msg, details={"input": python_script})
