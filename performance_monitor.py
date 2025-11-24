"""
Performance monitoring utilities for BOM API optimizations
"""

import time
import logging
import os
from functools import wraps
from typing import Dict, Any, Optional
import asyncio

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(os.path.join(os.path.dirname(__file__), 'api_calls.log'), mode='a'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Global performance metrics
_performance_metrics = {
    "api_calls": [],
    "database_queries": [],
    "embedding_operations": [],
    "total_processing_time": 0
}

def performance_monitor(operation_type: str):
    """
    Decorator to monitor performance of functions
    
    Args:
        operation_type: Type of operation being monitored
    """
    def decorator(func):
        @wraps(func)
        def sync_wrapper(*args, **kwargs):
            start_time = time.time()
            operation_name = f"{func.__name__}"
            
            logger.info(f" Starting {operation_type}: {operation_name}")
            
            try:
                result = func(*args, **kwargs)
                end_time = time.time()
                duration = end_time - start_time
                
                # Record metrics
                metric = {
                    "operation": operation_name,
                    "type": operation_type,
                    "duration": duration,
                    "success": True,
                    "timestamp": start_time
                }
                
                _performance_metrics[f"{operation_type}_operations" if operation_type != "api_calls" else operation_type].append(metric)
                
                logger.info(f" Completed {operation_type}: {operation_name} in {duration:.3f}s")
                
                return result
                
            except Exception as e:
                end_time = time.time()
                duration = end_time - start_time
                
                # Record failed operation
                metric = {
                    "operation": operation_name,
                    "type": operation_type,
                    "duration": duration,
                    "success": False,
                    "error": str(e),
                    "timestamp": start_time
                }
                
                _performance_metrics[f"{operation_type}_operations" if operation_type != "api_calls" else operation_type].append(metric)
                
                logger.error(f" Failed {operation_type}: {operation_name} in {duration:.3f}s - {e}")
                raise
        
        @wraps(func)
        async def async_wrapper(*args, **kwargs):
            start_time = time.time()
            operation_name = f"{func.__name__}"
            
            logger.info(f" Starting {operation_type}: {operation_name}")
            
            try:
                result = await func(*args, **kwargs)
                end_time = time.time()
                duration = end_time - start_time
                
                # Record metrics
                metric = {
                    "operation": operation_name,
                    "type": operation_type,
                    "duration": duration,
                    "success": True,
                    "timestamp": start_time
                }
                
                _performance_metrics[f"{operation_type}_operations" if operation_type != "api_calls" else operation_type].append(metric)
                
                logger.info(f" Completed {operation_type}: {operation_name} in {duration:.3f}s")
                
                return result
                
            except Exception as e:
                end_time = time.time()
                duration = end_time - start_time
                
                # Record failed operation
                metric = {
                    "operation": operation_name,
                    "type": operation_type,
                    "duration": duration,
                    "success": False,
                    "error": str(e),
                    "timestamp": start_time
                }
                
                _performance_metrics[f"{operation_type}_operations" if operation_type != "api_calls" else operation_type].append(metric)
                
                logger.error(f" Failed {operation_type}: {operation_name} in {duration:.3f}s - {e}")
                raise
        
        return async_wrapper if asyncio.iscoroutinefunction(func) else sync_wrapper
    return decorator

def log_cache_stats(cache_name: str, cache_dict: Dict, operation: str = "access"):
    """Log cache statistics"""
    cache_size = len(cache_dict)
    logger.info(f" Cache '{cache_name}' {operation}: {cache_size} items cached")

def generate_performance_report() -> Dict[str, Any]:
    """
    Generate a comprehensive performance report
    
    Returns:
        Dictionary containing performance metrics and analysis
    """
    report = {
        "summary": {},
        "details": _performance_metrics.copy(),
        "recommendations": []
    }
    
    # Calculate summary statistics
    total_operations = 0
    total_time = 0
    failed_operations = 0
    
    for operation_type, operations in _performance_metrics.items():
        if isinstance(operations, list) and operations:
            count = len(operations)
            durations = [op["duration"] for op in operations if "duration" in op]
            failures = [op for op in operations if not op.get("success", True)]
            
            if durations:
                total_operations += count
                total_time += sum(durations)
                failed_operations += len(failures)
                
                report["summary"][operation_type] = {
                    "count": count,
                    "total_time": sum(durations),
                    "avg_time": sum(durations) / len(durations),
                    "min_time": min(durations),
                    "max_time": max(durations),
                    "failures": len(failures),
                    "success_rate": (count - len(failures)) / count * 100
                }
    
    report["summary"]["overall"] = {
        "total_operations": total_operations,
        "total_time": total_time,
        "failed_operations": failed_operations,
        "success_rate": (total_operations - failed_operations) / total_operations * 100 if total_operations > 0 else 0
    }
    
    # Generate recommendations
    if total_time > 300:  # More than 5 minutes
        report["recommendations"].append("Consider implementing more aggressive caching")
    
    if failed_operations > total_operations * 0.1:  # More than 10% failures
        report["recommendations"].append("High failure rate detected - check error handling")
    
    # Check for specific bottlenecks
    for operation_type, stats in report["summary"].items():
        if operation_type != "overall" and isinstance(stats, dict):
            if stats.get("avg_time", 0) > 30:  # More than 30 seconds average
                report["recommendations"].append(f"Optimize {operation_type} - high average time")
    
    return report

def print_performance_report():
    """Print a formatted performance report to console and log"""
    report = generate_performance_report()
    
    logger.info("\n" + "="*60)
    logger.info(" BOM API PERFORMANCE REPORT")
    logger.info("="*60)
    
    # Print summary
    overall = report["summary"].get("overall", {})
    logger.info(f" Total Operations: {overall.get('total_operations', 0)}")
    logger.info(f" Total Time: {overall.get('total_time', 0):.2f} seconds")
    logger.info(f" Success Rate: {overall.get('success_rate', 0):.1f}%")
    logger.info(f" Failed Operations: {overall.get('failed_operations', 0)}")
    
    # Print operation-specific stats
    for operation_type, stats in report["summary"].items():
        if operation_type != "overall" and isinstance(stats, dict):
            logger.info(f"\n {operation_type.upper()}:")
            logger.info(f"  - Count: {stats.get('count', 0)}")
            logger.info(f"  - Total Time: {stats.get('total_time', 0):.2f}s")
            logger.info(f"  - Average Time: {stats.get('avg_time', 0):.2f}s")
            logger.info(f"  - Min/Max Time: {stats.get('min_time', 0):.2f}s / {stats.get('max_time', 0):.2f}s")
            logger.info(f"  - Success Rate: {stats.get('success_rate', 0):.1f}%")
    
    # Print recommendations
    if report["recommendations"]:
        logger.info(f"\n RECOMMENDATIONS:")
        for i, rec in enumerate(report["recommendations"], 1):
            logger.info(f"  {i}. {rec}")
    else:
        logger.info(f"\n Performance looks good - no specific recommendations!")
    
    logger.info("="*60)

def reset_performance_metrics():
    """Reset all performance metrics"""
    global _performance_metrics
    _performance_metrics = {
        "api_calls": [],
        "database_queries": [],
        "embedding_operations": [],
        "total_processing_time": 0
    }
    logger.info(" Performance metrics reset")

def compare_before_after(before_time: float, after_time: float, operation: str):
    """Compare performance before and after optimization"""
    improvement = before_time - after_time
    improvement_pct = (improvement / before_time * 100) if before_time > 0 else 0
    
    if improvement > 0:
        logger.info(f" {operation} improved by {improvement:.2f}s ({improvement_pct:.1f}% faster)")
    else:
        logger.warning(f" {operation} slower by {abs(improvement):.2f}s ({abs(improvement_pct):.1f}% slower)")
    
    return improvement_pct

# Context manager for tracking operation time
class PerformanceTimer:
    def __init__(self, operation_name: str, operation_type: str = "general"):
        self.operation_name = operation_name
        self.operation_type = operation_type
        self.start_time = None
        self.end_time = None
    
    def __enter__(self):
        self.start_time = time.time()
        logger.info(f" Starting {self.operation_type}: {self.operation_name}")
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.end_time = time.time()
        duration = self.end_time - self.start_time
        
        success = exc_type is None
        status = "" if success else ""
        
        logger.info(f"{status} {self.operation_type}: {self.operation_name} completed in {duration:.3f}s")
        
        # Record metric
        metric = {
            "operation": self.operation_name,
            "type": self.operation_type,
            "duration": duration,
            "success": success,
            "timestamp": self.start_time
        }
        
        if exc_type:
            metric["error"] = str(exc_val)
        
        operation_key = f"{self.operation_type}_operations" if self.operation_type != "api_calls" else self.operation_type
        if operation_key not in _performance_metrics:
            _performance_metrics[operation_key] = []
        
        _performance_metrics[operation_key].append(metric)
    
    @property
    def duration(self) -> Optional[float]:
        """Get the duration if the timer has completed"""
        if self.start_time and self.end_time:
            return self.end_time - self.start_time
        return None
