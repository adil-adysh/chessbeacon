"""Small test double for the pending-query state owned by AnalysisOrchestrator."""


class AnalysisIntentStub:
	def __init__(self, **attributes):
		self.pending_engine_action = None
		self.widened_candidate_rank = None
		self.branch_analysis_auto_enabled = False
		self.__dict__.update(attributes)

	def set_pending_engine_action(self, action):
		self.pending_engine_action = action

	def cancel(self, *_args, **_kwargs):
		return None

	def set_widened_candidate_rank(self, rank):
		self.widened_candidate_rank = rank

	def set_branch_analysis_auto_enabled(self, enabled):
		self.branch_analysis_auto_enabled = enabled
