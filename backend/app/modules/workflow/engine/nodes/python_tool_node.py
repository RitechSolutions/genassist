"""
Python tool node implementation using the BaseNode class.
"""

from typing import Dict, Any
import logging

from app.modules.workflow.engine.base_node import BaseNode
from app.modules.workflow.engine.node_result import SCRIPT_FAILED, node_failure
from app.modules.workflow.utils import execute_python_code, script_error

logger = logging.getLogger(__name__)


class PythonToolNode(BaseNode):
    """Python code tool node using the BaseNode approach"""

    async def process(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Process a Python code tool node with dynamic parameter replacement.

        Args:
            config: The resolved configuration for the node

        Returns:
            Dictionary with Python code execution results
        """
        # Get configuration values (already resolved by BaseNode)
        code = config.get("code", "")
        unwrap = config.get("unwrap", False)
        # Correct dict unpacking and set_node_input usage
        input_data = self.input_data if self.input_data else {}
        input_data["python_script"] = code
        self.set_node_input(input_data)

        # Validate code
        if not code:
            error_msg = "No Python code specified for Python tool"
            logger.error(error_msg)
            return node_failure(error_msg, code=400, output={"status": 400, "data": {"error": error_msg}})

        try:
            # Execute the Python code with resolved params from code_params
            response = await execute_python_code(code, self.code_params or {})
            failure = script_error(response)
            if failure:
                # Imported here: it loads the ML libraries
                from app.modules.workflow.engine.nodes.ml.training_parquet import script_hint

                failure += script_hint(code, self.code_params)
            if unwrap:
                response = response.get("result", None)
            if failure:
                return node_failure(f"Python tool script failed: {failure}", code=SCRIPT_FAILED, output=response)
            return response

        except Exception as e:
            error_msg = f"Error processing Python tool: {str(e)}"
            logger.error(error_msg)
            return node_failure(error_msg, code=500, output={"status": 500, "data": {"error": error_msg}})
