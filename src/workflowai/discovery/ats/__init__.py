from workflowai.discovery.ats.ashby import AshbySource
from workflowai.discovery.ats.greenhouse import GreenhouseSource
from workflowai.discovery.ats.lever import LeverSource
from workflowai.discovery.ats.recruitee import RecruiteeSource
from workflowai.discovery.ats.smartrecruiters import SmartRecruitersSource
from workflowai.discovery.ats.workable import WorkableSource

ATS_REGISTRY = {
    "greenhouse": GreenhouseSource,
    "lever": LeverSource,
    "ashby": AshbySource,
    "workable": WorkableSource,
    "recruitee": RecruiteeSource,
    "smartrecruiters": SmartRecruitersSource,
}

__all__ = [
    "ATS_REGISTRY",
    "AshbySource",
    "GreenhouseSource",
    "LeverSource",
    "RecruiteeSource",
    "SmartRecruitersSource",
    "WorkableSource",
]
