"""State transitions; the robot actor lives in agents.robot_agent."""

from robot_fleet.agents.state_machine import can_transition, transition_robot

__all__ = ["can_transition", "transition_robot"]
