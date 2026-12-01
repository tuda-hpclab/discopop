# This file is part of the DiscoPoP software (http://www.discopop.tu-darmstadt.de)
#
# Copyright (c) 2020, Technische Universitaet Darmstadt, Germany
#
# This software may be modified and distributed under the terms of
# the 3-Clause BSD License.  See the LICENSE file in the package base
# directory for details.

from discopop_gui.Visualizers.WithSidebar import WithSidebar


def main() -> None:
    visualizer = WithSidebar()
    visualizer.run()


if __name__ == "__main__":
    main()
