#ifndef FHE_UNIT_H
#define FHE_UNIT_H

#include <vector>
#include <algorithm>
#include "../sim/Sim_Defs.h"

namespace SSD_Components
{
	enum class FHE_Op_Type { NONE, ADD, MUL };

	//Analytical timing model of the FHE unit (latencies come from the RTL/Vivado results).
	//Static configuration, filled once from Device_Parameter_Set (same style as other MQSim parameter sets).
	class FHE_Unit
	{
	public:
		static sim_time_type Add_latency_per_poly;   //ns: time of one polynomial addition (e.g., 32 cycles * 4 ns = 128 ns)
		static sim_time_type Mul_latency_per_poly;   //ns: time of one polynomial multiplication
		static unsigned int  Poly_size_in_byte;      //bytes per polynomial (1024 coeff * 1 B = 1024)
		static unsigned int  Unit_count;             //number of parallel FHE units

		//Books the earliest free unit and returns the time at which the result is ready.
		static sim_time_type Reserve(FHE_Op_Type op, unsigned int operand_size_in_byte, sim_time_type now)
		{
			if (busy_until.size() != Unit_count) busy_until.assign(Unit_count, 0);
			unsigned int polys = (operand_size_in_byte + Poly_size_in_byte - 1) / Poly_size_in_byte;
			if (polys == 0) polys = 1;
			sim_time_type latency = polys * (op == FHE_Op_Type::MUL ? Mul_latency_per_poly : Add_latency_per_poly);
			auto unit = std::min_element(busy_until.begin(), busy_until.end());
			sim_time_type start = std::max(now, *unit);
			*unit = start + latency;
			return *unit;
		}
	private:
		static std::vector<sim_time_type> busy_until;
	};
}
#endif
